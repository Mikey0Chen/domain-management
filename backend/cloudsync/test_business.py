import csv
import io
import uuid
from datetime import timedelta
from unittest.mock import patch

from accounts.models import ProjectGrant
from accounts.test_helpers import create_test_user, verified_session
from django.db import DatabaseError
from django.test import Client, TestCase, TransactionTestCase
from django.utils import timezone
from inventory.models import AuditEvent, Project

from .models import CloudAccount, DomainAsset, RenewalEvent, RenewalRequest, SyncRun
from .provider import observation
from .service import commit_snapshot
from .tests import raw


class BusinessTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name="业务项目")
        cls.other = Project.objects.create(name="隔离项目")
        cls.admin, _, _ = create_test_user("business-admin", "domain_admin", False)
        cls.owner, _, _ = create_test_user("business-owner", "owner", False)
        cls.approver, _, _ = create_test_user("business-approver", "approver", False)
        cls.security, _, _ = create_test_user("business-security", "security_admin", False)
        for user in (cls.admin, cls.owner, cls.approver):
            ProjectGrant.objects.create(user=user, project=cls.project)
        cls.account = CloudAccount.objects.create(
            slug="business", name="业务测试连接", default_project=cls.project, enabled=True
        )
        cls.asset = DomainAsset.objects.create(
            account=cls.account,
            name="business.example",
            project_scope=cls.project,
            last_seen_at=timezone.now(),
            expires_on=timezone.localdate() + timedelta(days=10),
        )
        cls.hidden = DomainAsset.objects.create(
            account=cls.account,
            name="hidden.example",
            project_scope=cls.other,
            last_seen_at=timezone.now(),
            expires_on=cls.asset.expires_on,
        )

    def setUp(self):
        verified_session(self.client, self.admin)

    def post(self, url, data):
        return self.client.post(url, data, content_type="application/json")

    def edit(self, data, asset=None):
        return self.client.patch(
            f"/api/v1/cloud/assets/{(asset or self.asset).pk}/business",
            data,
            content_type="application/json",
        )

    def submit(self, **overrides):
        return self.post(
            f"/api/v1/cloud/assets/{self.asset.pk}/renewals",
            {
                "submission_key": str(uuid.uuid4()),
                "decision": "renew",
                "reason": "业务继续使用",
                "baseline_expires_on": str(self.asset.expires_on),
                **overrides,
            },
        )

    def transition(self, item, action, version=None):
        return self.post(
            f"/api/v1/renewals/{item.pk}",
            {"action": action, "version": version or item.version, "note": "经核实确认"},
        )

    def pending(self, **overrides):
        response = self.submit(**overrides)
        self.assertEqual(response.status_code, 201, response.content)
        return RenewalRequest.objects.get(pk=response.json()["result"]["id"])

    def test_business_edit_audit_and_version_conflict(self):
        result = self.edit(
            {
                "version": 1,
                "responsible_user_id": self.owner.pk,
                "purpose": "官网",
                "tags": ["品牌", "品牌"],
            }
        )
        self.assertEqual(result.status_code, 200, result.content)
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.tags, ["品牌"])
        self.assertEqual(self.asset.responsible_user, self.owner)
        self.assertEqual(self.asset.business_version, 2)
        event = AuditEvent.objects.get(action="asset.business_updated")
        self.assertEqual(event.changes["before"]["purpose"], "")
        self.assertEqual(event.changes["after"]["purpose"], "官网")
        self.assertEqual(self.edit({"version": 1, "purpose": "覆盖"}).status_code, 409)

    def test_owner_only_edits_purpose_and_notes_in_scope(self):
        verified_session(self.client, self.owner)
        self.assertEqual(
            self.edit({"version": 1, "notes": "<script>plain text</script>"}).status_code, 200
        )
        self.assertEqual(
            self.edit({"version": 2, "project_id": str(self.other.pk)}).status_code, 403
        )
        self.assertEqual(self.edit({"version": 1, "purpose": "越权"}, self.hidden).status_code, 404)

    def test_unknown_fields_cloud_fields_and_wrong_roles_rejected(self):
        self.assertEqual(self.edit({"version": 1, "expires_on": "2099-01-01"}).status_code, 400)
        for user in (self.approver, self.security):
            verified_session(self.client, user)
            self.assertEqual(self.edit({"version": 1, "purpose": "拒绝"}).status_code, 403)

    def test_assignment_checks_target_project_and_active_owner(self):
        self.assertEqual(
            self.edit({"version": 1, "project_id": str(self.other.pk)}).status_code, 403
        )
        self.assertEqual(
            self.edit({"version": 1, "responsible_user_id": self.approver.pk}).status_code, 400
        )
        self.owner.is_active = False
        self.owner.save()
        self.assertEqual(
            self.edit({"version": 1, "responsible_user_id": self.owner.pk}).status_code, 400
        )

    def test_batch_reports_partial_denial_and_stale_versions_without_writing_them(self):
        response = self.post(
            "/api/v1/cloud/assets/batch",
            {
                "items": [
                    {"id": str(self.asset.pk), "version": 1},
                    {"id": str(self.hidden.pk), "version": 1},
                ],
                "tags": ["核实"],
            },
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            sorted(r["status"] for r in response.json()["results"]), ["failed", "success"]
        )
        self.hidden.refresh_from_db()
        self.asset.refresh_from_db()
        self.assertEqual(self.hidden.tags, [])
        self.assertEqual(self.asset.tags, ["核实"])
        response = self.post(
            "/api/v1/cloud/assets/batch",
            {"items": [{"id": str(self.asset.pk), "version": 1}], "tags": []},
        )
        self.assertEqual(response.json()["results"][0]["status"], "failed")

    def test_audit_failure_rolls_back_edit_and_whole_batch(self):
        with patch("cloudsync.business.record", side_effect=DatabaseError()):
            self.assertEqual(self.edit({"version": 1, "purpose": "不能落库"}).status_code, 500)
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.purpose, "")
        self.assertEqual(self.asset.business_version, 1)

    def test_export_scoped_filters_and_formula_protection(self):
        self.asset.purpose, self.asset.tags = '  =HYPERLINK("bad")', ["品牌"]
        self.asset.save()
        result = self.post("/api/v1/cloud/assets/export", {"tag": "品牌"})
        self.assertEqual(result.status_code, 200, result.content)
        rows = list(csv.reader(io.StringIO(result.content.decode("utf-8-sig"))))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1][4], '\'  =HYPERLINK("bad")')
        self.assertNotIn("hidden.example", result.content.decode())
        self.assertEqual(result["Cache-Control"], "no-store")
        self.assertTrue(AuditEvent.objects.filter(action="asset.export_released").exists())
        verified_session(self.client, self.security)
        self.assertEqual(self.post("/api/v1/cloud/assets/export", {}).status_code, 403)

    def test_business_options_do_not_disclose_other_projects(self):
        result = self.client.get("/api/v1/cloud/options").json()
        self.assertEqual([p["id"] for p in result["projects"]], [str(self.project.pk)])
        self.assertNotIn(self.approver.pk, [p["id"] for p in result["people"]])

    def test_security_admin_can_create_project_without_automatic_grants(self):
        self.assertEqual(self.post("/api/v1/projects", {"name": "新业务"}).status_code, 403)
        verified_session(self.client, self.security)
        response = self.post("/api/v1/projects", {"name": "新业务"})
        self.assertEqual(response.status_code, 201)
        self.assertFalse(
            ProjectGrant.objects.filter(project_id=response.json()["result"]["id"]).exists()
        )
        self.assertEqual(self.post("/api/v1/projects", {"name": "新业务"}).status_code, 409)
        self.assertTrue(AuditEvent.objects.filter(action="project.created").exists())

    def test_revoked_owner_role_or_project_is_reported_as_needing_handover(self):
        self.assertEqual(
            self.edit({"version": 1, "responsible_user_id": self.owner.pk}).status_code, 200
        )
        ProjectGrant.objects.filter(user=self.owner).delete()
        data = self.client.get("/api/v1/cloud/assets", {"risk": "unassigned"}).json()
        self.assertEqual(data["count"], 1)
        self.assertFalse(data["results"][0]["responsible_valid"])
        ProjectGrant.objects.create(user=self.owner, project=self.project)
        self.owner.securityprofile.role = "approver"
        self.owner.securityprofile.save()
        self.assertFalse(
            self.client.get(f"/api/v1/cloud/assets/{self.asset.pk}").json()["result"][
                "responsible_valid"
            ]
        )

    def test_batch_and_submission_reject_unknown_fields_and_duplicate_ids(self):
        self.assertEqual(self.submit(status="verified").status_code, 400)
        entry = {"id": str(self.asset.pk), "version": 1}
        response = self.post("/api/v1/cloud/assets/batch", {"items": [entry, entry], "tags": []})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            self.post("/api/v1/cloud/assets/export", {"endpoint": "bad"}).status_code, 400
        )

    def test_creation_idempotency_and_duplicate_cross_account_domain(self):
        key = str(uuid.uuid4())
        item = self.pending(submission_key=key)
        result = self.submit(submission_key=key)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["result"]["id"], str(item.pk))
        self.assertEqual(self.submit(submission_key=key, reason="变更请求").status_code, 409)
        self.assertEqual(self.submit().status_code, 409)
        other_account = CloudAccount.objects.create(
            slug="other", name="另一连接", default_project=self.project
        )
        duplicate = DomainAsset.objects.create(
            account=other_account,
            name=self.asset.name,
            project_scope=self.project,
            expires_on=self.asset.expires_on,
            last_seen_at=timezone.now(),
        )
        self.asset = duplicate
        self.assertEqual(self.submit().status_code, 409)

    def test_approval_requires_separate_role_and_forbids_self_approval_after_role_change(self):
        item = self.pending()
        self.assertEqual(self.transition(item, "approve").status_code, 403)
        profile = self.admin.securityprofile
        profile.role = "approver"
        profile.save()
        verified_session(self.client, self.admin)
        self.assertEqual(self.transition(item, "approve").status_code, 403)

    def test_approval_version_and_audit_rollback(self):
        item = self.pending()
        verified_session(self.client, self.approver)
        with patch("cloudsync.renewals.record", side_effect=DatabaseError()):
            self.assertEqual(self.transition(item, "approve").status_code, 500)
        item.refresh_from_db()
        self.assertEqual(item.status, "pending")
        self.assertEqual(item.events.count(), 1)
        self.assertEqual(self.transition(item, "approve").status_code, 200)
        self.assertEqual(self.transition(item, "approve").status_code, 409)

    def test_abandon_observation_conflict_and_execution_is_forbidden(self):
        self.asset.auto_renew = True
        self.asset.save()
        item = self.pending(decision="abandon")
        verified_session(self.client, self.approver)
        response = self.transition(item, "approve")
        self.assertEqual(response.json()["result"]["status"], "observing")
        self.assertTrue(response.json()["result"]["auto_renew"])
        item.refresh_from_db()
        verified_session(self.client, self.admin)
        self.assertEqual(self.transition(item, "execute").status_code, 409)

    def test_unknown_or_changed_date_blocks_submission_and_approval(self):
        self.assertEqual(self.submit(baseline_expires_on="2000-01-01").status_code, 409)
        item = self.pending()
        DomainAsset.objects.filter(pk=self.asset.pk).update(expires_on=None)
        verified_session(self.client, self.approver)
        self.assertEqual(self.transition(item, "approve").status_code, 409)
        self.assertEqual(self.transition(item, "reject").status_code, 200)

    def test_move_with_open_request_rejected_and_renewal_scope(self):
        item = self.pending()
        self.assertEqual(self.client.get(f"/api/v1/renewals/{item.pk}").status_code, 200)
        ProjectGrant.objects.create(user=self.admin, project=self.other)
        self.assertEqual(
            self.edit({"version": 1, "project_id": str(self.other.pk)}).status_code, 409
        )
        ProjectGrant.objects.filter(user=self.admin, project=self.project).delete()
        self.assertEqual(self.client.get("/api/v1/renewals").json()["count"], 0)
        self.assertEqual(self.client.get(f"/api/v1/renewals/{item.pk}").status_code, 404)
        self.assertEqual(self.transition(item, "cancel").status_code, 404)

    def test_csrf_required_for_every_mutation_and_export(self):
        item = self.pending()
        client = Client(enforce_csrf_checks=True)
        verified_session(client, self.admin)
        for url in (
            "/api/v1/cloud/assets/batch",
            "/api/v1/cloud/assets/export",
            f"/api/v1/cloud/assets/{self.asset.pk}/renewals",
            f"/api/v1/renewals/{item.pk}",
        ):
            self.assertEqual(client.post(url, {}, content_type="application/json").status_code, 403)
        self.assertEqual(
            client.patch(
                f"/api/v1/cloud/assets/{self.asset.pk}/business",
                {},
                content_type="application/json",
            ).status_code,
            403,
        )

    def verifying(self):
        item = self.pending()
        verified_session(self.client, self.approver)
        self.assertEqual(self.transition(item, "approve").status_code, 200)
        item.refresh_from_db()
        verified_session(self.client, self.admin)
        self.assertEqual(self.transition(item, "execute").status_code, 200)
        item.refresh_from_db()
        return item

    def snapshot(self, expiration, started=None):
        run = SyncRun.objects.create(
            account=self.account,
            status="running",
            started_at=started or timezone.now(),
            lease_until=timezone.now() + timedelta(minutes=5),
            request_ids=[str(uuid.uuid4())],
        )
        item = observation(raw(self.asset.name, ExpirationDateLong=None))
        from dataclasses import replace

        commit_snapshot(run.pk, [replace(item, expires_on=expiration)])
        return run

    def test_only_new_complete_cloud_snapshot_can_verify_extension(self):
        item = self.verifying()
        self.snapshot(item.baseline_expires_on)
        item.refresh_from_db()
        self.assertEqual(item.status, "verifying")
        self.snapshot(None)
        item.refresh_from_db()
        self.assertEqual(item.status, "verifying")
        extended = item.baseline_expires_on + timedelta(days=365)
        self.snapshot(extended, started=item.execution_registered_at - timedelta(seconds=1))
        item.refresh_from_db()
        self.assertEqual(item.status, "verifying")
        run = self.snapshot(extended)
        item.refresh_from_db()
        self.assertEqual(item.status, "verified")
        self.assertEqual(item.verification_run_id, run.pk)
        self.assertEqual(item.verified_expires_on, extended)
        self.snapshot(extended)
        self.assertEqual(RenewalEvent.objects.filter(renewal=item, action="verified").count(), 1)

    def test_verification_audit_failure_rolls_back_snapshot_and_state(self):
        item = self.verifying()
        with patch("cloudsync.verification.AuditEvent.objects.create", side_effect=DatabaseError()):
            with self.assertRaises(DatabaseError):
                self.snapshot(item.baseline_expires_on + timedelta(days=365))
        item.refresh_from_db()
        self.asset.refresh_from_db()
        self.assertEqual(item.status, "verifying")
        self.assertEqual(self.asset.expires_on, item.baseline_expires_on)

    def test_extension_synced_before_execution_registration_allows_late_registration(self):
        item = self.pending()
        verified_session(self.client, self.approver)
        self.assertEqual(self.transition(item, "approve").status_code, 200)
        item.refresh_from_db()
        extended = item.baseline_expires_on + timedelta(days=365)
        self.snapshot(extended)
        item.refresh_from_db()
        self.assertEqual(item.status, "approved")
        verified_session(self.client, self.admin)
        self.assertEqual(self.transition(item, "execute").status_code, 200)
        item.refresh_from_db()
        self.assertEqual(item.status, "verifying")
        self.snapshot(extended)
        item.refresh_from_db()
        self.assertEqual(item.status, "verified")

    def test_missing_snapshot_does_not_verify_and_cancel_preserves_history(self):
        item = self.verifying()
        run = SyncRun.objects.create(
            account=self.account,
            status="running",
            started_at=timezone.now(),
            lease_until=timezone.now() + timedelta(minutes=5),
        )
        commit_snapshot(run.pk, [])
        item.refresh_from_db()
        self.assertEqual(item.status, "verifying")
        self.assertEqual(self.transition(item, "cancel").status_code, 200)
        self.assertEqual(item.events.count(), 4)


class ConcurrentBusinessTests(TransactionTestCase):
    def test_parallel_edits_only_apply_one_version(self):
        from concurrent.futures import ThreadPoolExecutor

        from django.db import close_old_connections, connections

        project = Project.objects.create(name="并发测试")
        account = CloudAccount.objects.create(
            slug="parallel", name="并发连接", default_project=project
        )
        asset = DomainAsset.objects.create(
            account=account,
            project_scope=project,
            name="concurrent.example",
            last_seen_at=timezone.now(),
        )
        user, _, _ = create_test_user("concurrent-admin")
        clients = [Client(), Client()]
        for client in clients:
            verified_session(client, user)

        def update(client):
            close_old_connections()
            try:
                return client.patch(
                    f"/api/v1/cloud/assets/{asset.pk}/business",
                    {"version": 1, "purpose": "并发写入"},
                    content_type="application/json",
                ).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(update, clients))
        self.assertEqual(sorted(statuses), [200, 409])
        asset.refresh_from_db()
        self.assertEqual(asset.business_version, 2)
        self.assertEqual(AuditEvent.objects.filter(action="asset.business_updated").count(), 1)

    def test_submission_and_account_disable_serialize_without_server_error(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        from django.db import close_old_connections, connections

        project = Project.objects.create(name="并发停用")
        cloud = CloudAccount.objects.create(
            slug="disable", name="停用测试", default_project=project
        )
        asset = DomainAsset.objects.create(
            account=cloud,
            project_scope=project,
            name="disable.example",
            last_seen_at=timezone.now(),
            expires_on=timezone.localdate() + timedelta(days=10),
        )
        user, _, _ = create_test_user("disable-requester")
        security, _, _ = create_test_user("disable-security", "security_admin", False)
        actor_client, admin_client = Client(), Client()
        verified_session(actor_client, user)
        verified_session(admin_client, security)
        gate = Barrier(2)

        def submit():
            close_old_connections()
            try:
                gate.wait(timeout=5)
                return actor_client.post(
                    f"/api/v1/cloud/assets/{asset.pk}/renewals",
                    {
                        "submission_key": str(uuid.uuid4()),
                        "decision": "renew",
                        "reason": "并发提交",
                        "baseline_expires_on": str(asset.expires_on),
                    },
                    content_type="application/json",
                ).status_code
            finally:
                connections.close_all()

        def disable():
            close_old_connections()
            try:
                gate.wait(timeout=5)
                return admin_client.patch(
                    f"/api/v1/accounts/{user.pk}",
                    {"is_active": False},
                    content_type="application/json",
                ).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            submitted, disabled = pool.submit(submit), pool.submit(disable)
            self.assertIn(submitted.result(timeout=10), [201, 401, 403])
            self.assertEqual(disabled.result(timeout=10), 200)
        self.assertEqual(actor_client.get("/api/v1/renewals").status_code, 401)
