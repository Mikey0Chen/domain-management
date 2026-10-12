import io
from datetime import timedelta
from unittest.mock import patch

from accounts.test_helpers import create_test_user, verified_session
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, IntegrityError, transaction
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from .models import AuditEvent, DemoDomain, ServiceHeartbeat


@override_settings(ENABLE_DEMO=True, APP_ENV="test")
class DemoApiTests(TransactionTestCase):
    def setUp(self):
        call_command("seed_demo", stdout=io.StringIO())
        user, _, _ = create_test_user()
        verified_session(self.client, user)

    def test_seed_is_idempotent_and_preserves_existing_edits(self):
        item = DemoDomain.objects.get(name="atlas.example")
        item.owner = "Changed owner"
        item.save()
        call_command("seed_demo", stdout=io.StringIO())
        self.assertEqual(DemoDomain.objects.count(), 8)
        item.refresh_from_db()
        self.assertEqual(item.owner, "Changed owner")

    def test_search_and_risk_filters_use_database(self):
        response = self.client.get("/api/v1/demo/domains", {"q": "atlas"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["count"], 1)
        self.assertEqual(response.json()["results"][0]["name"], "atlas.example")
        response = self.client.get("/api/v1/demo/domains", {"risk": "due"})
        self.assertEqual(response.json()["count"], 3)
        self.assertTrue(all(0 <= row["days_remaining"] <= 30 for row in response.json()["results"]))
        response = self.client.get("/api/v1/demo/domains", {"risk": "unassigned"})
        self.assertEqual(response.json()["count"], 2)

    def test_boundary_dates_and_pagination(self):
        item = DemoDomain.objects.get(name="atlas.example")
        for offset, expected in [(0, True), (30, True), (31, False), (-1, False)]:
            item.expires_on = timezone.localdate() + timedelta(days=offset)
            item.save()
            data = self.client.get("/api/v1/demo/domains", {"risk": "due"}).json()
            self.assertEqual(any(row["id"] == str(item.pk) for row in data["results"]), expected)
        response = self.client.get("/api/v1/demo/domains", {"page": 2})
        self.assertEqual(response.json()["results"], [])

    def test_invalid_queries_are_rejected(self):
        for query in [{"page": 0}, {"page": "bad"}, {"risk": "other"}, {"q": "x" * 101}]:
            self.assertEqual(self.client.get("/api/v1/demo/domains", query).status_code, 400)

    def test_writes_are_not_exposed(self):
        self.assertEqual(self.client.post("/api/v1/demo/domains", {}).status_code, 405)

    def test_demo_can_be_disabled(self):
        with override_settings(ENABLE_DEMO=False):
            self.assertEqual(self.client.get("/api/v1/demo/domains").status_code, 404)
            self.assertEqual(self.client.get("/api/v1/demo/overview").status_code, 404)
            with self.assertRaises(CommandError):
                call_command("seed_demo")

    def test_database_rejects_non_reserved_demo_domains(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            DemoDomain.objects.filter(name="atlas.example").update(name="real-company.com")

    def test_audit_and_request_id_do_not_trust_client_header(self):
        response = self.client.get("/api/v1/demo/domains", HTTP_X_REQUEST_ID="forged")
        self.assertNotEqual(response["X-Request-ID"], "forged")
        event = AuditEvent.objects.get(action="demo.domains.list")
        self.assertEqual(str(event.request_id), response["X-Request-ID"])
        self.assertEqual(response["Cache-Control"], "no-store")

    def test_audit_failure_prevents_successful_read(self):
        with patch("accounts.audit.AuditEvent.objects.create", side_effect=DatabaseError("secret")):
            response = self.client.get("/api/v1/demo/domains")
        self.assertEqual(response.status_code, 500)
        self.assertNotIn("secret", response.content.decode())

    def test_overview_reflects_worker_lifecycle(self):
        self.assertFalse(self.client.get("/api/v1/demo/overview").json()["worker_available"])
        call_command("runworker", once=True)
        call_command("checkworker")
        data = self.client.get("/api/v1/demo/overview").json()
        self.assertTrue(data["worker_available"])
        self.assertEqual((data["total"], data["due"], data["expired"]), (8, 3, 1))
        ServiceHeartbeat.objects.update(last_seen=timezone.now() - timedelta(minutes=2))
        with self.assertRaises(CommandError):
            call_command("checkworker")

    def test_readiness_failure_is_generic(self):
        with patch("inventory.views.connection.cursor", side_effect=DatabaseError("password")):
            response = self.client.get("/api/health/ready")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("password", response.content.decode())
        self.assertEqual(self.client.get("/api/health/live").status_code, 200)

    def test_detail_is_read_from_database_and_audited(self):
        item = DemoDomain.objects.first()
        response = self.client.get(f"/api/v1/demo/domains/{item.pk}")
        self.assertEqual(response.json()["result"]["id"], str(item.pk))
        self.assertTrue(AuditEvent.objects.filter(action="demo.domains.detail").exists())
