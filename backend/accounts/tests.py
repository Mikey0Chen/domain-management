import io
import json
import logging
from datetime import timedelta
from unittest.mock import patch

from config.middleware import JsonFormatter
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import DatabaseError
from django.test import Client, TransactionTestCase, override_settings
from django.utils import timezone
from inventory.models import AuditEvent, DemoDomain, Project

from .models import AuthThrottle, ProjectGrant
from .test_helpers import create_test_user, verified_session


@override_settings(ENABLE_DEMO=True, APP_ENV="test")
class AccessTests(TransactionTestCase):
    def setUp(self):
        call_command("seed_demo", stdout=io.StringIO())
        self.user, self.password, self.seed = create_test_user()
        self.client = Client(enforce_csrf_checks=True)

    def post(self, path, data=None, client=None, method="post"):
        client = client or self.client
        token = client.get("/api/v1/auth/session", secure=True).json()["csrf_token"]
        return getattr(client, method)(
            path,
            data=json.dumps(data or {}),
            content_type="application/json",
            secure=True,
            HTTP_X_CSRFTOKEN=token,
            HTTP_ORIGIN="https://testserver",
        )

    def password_step(self, client=None):
        return self.post(
            "/api/v1/auth/login",
            {"username": self.user.username, "password": self.password},
            client=client,
        )

    def test_anonymous_cannot_read_but_password_login_can(self):
        self.assertEqual(self.client.get("/api/v1/demo/domains").status_code, 401)
        self.assertEqual(self.password_step().status_code, 200)
        self.assertEqual(self.client.get("/api/v1/demo/domains").status_code, 200)
        self.assertIsNotNone(self.client.get("/api/v1/auth/session").json()["user"])

    def test_login_requires_csrf_even_when_anonymous(self):
        result = self.client.post(
            "/api/v1/auth/login",
            data=json.dumps({"username": self.user.username, "password": self.password}),
            content_type="application/json",
            secure=True,
        )
        self.assertEqual(result.status_code, 403)
        self.assertTrue(AuditEvent.objects.filter(action="auth.csrf_denied").exists())

    def test_denied_access_is_audited_without_query_content(self):
        response = self.client.get("/api/v1/demo/domains", {"q": "sensitive-query-value"})
        self.assertEqual(response.status_code, 401)
        event = AuditEvent.objects.get(action="access.denied")
        self.assertEqual(event.outcome, "denied")
        self.assertNotIn("sensitive-query-value", json.dumps(event.changes))

    def test_framework_logs_do_not_echo_untrusted_url_or_header(self):
        for name in ["django.request", "django.security.csrf", "django.security.DisallowedHost"]:
            record = logging.LogRecord(name, logging.WARNING, "", 0, "private-value", (), None)
            self.assertNotIn("private-value", JsonFormatter().format(record))

    def test_password_login_and_logout_without_mfa_seed(self):
        response = self.password_step()
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["user"]["username"], self.user.username)
        self.assertNotIn("mfa_required", response.json())
        self.assertEqual(self.client.get("/api/v1/demo/domains").status_code, 200)
        self.assertEqual(self.post("/api/v1/auth/logout").status_code, 200)
        self.assertEqual(self.client.get("/api/v1/demo/domains").status_code, 401)

    def initial_login(self, client=None):
        profile = self.user.securityprofile
        profile.must_change_password = True
        profile.save()
        return self.password_step(client)

    def test_initial_password_change_gates_access_and_invalidates_original(self):
        response = self.initial_login()
        self.assertTrue(response.json()["password_change_required"])
        self.assertEqual(self.client.get("/api/v1/demo/domains").status_code, 401)
        self.assertEqual(
            self.post("/api/v1/auth/password/initial", {"new_password": self.password}).status_code,
            400,
        )
        new_password = "Personal-Login!" + self.password
        response = self.post("/api/v1/auth/password/initial", {"new_password": new_password})
        self.assertEqual(response.status_code, 200, response.content)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(new_password))
        self.assertFalse(self.user.securityprofile.must_change_password)
        self.assertNotIn(new_password, json.dumps(list(AuditEvent.objects.values()), default=str))
        self.assertEqual(self.client.get("/api/v1/demo/domains").status_code, 200)
        self.assertEqual(self.password_step().status_code, 400)

    def test_old_initial_challenge_cannot_change_password_again(self):
        second = Client(enforce_csrf_checks=True)
        self.initial_login()
        self.password_step(second)
        response = self.post(
            "/api/v1/auth/password/initial", {"new_password": "New-Personal!" + self.password}
        )
        self.assertEqual(response.status_code, 200)
        response = self.post(
            "/api/v1/auth/password/initial",
            {"new_password": "Other-Personal!" + self.password},
            client=second,
        )
        self.assertEqual(response.status_code, 401)

    def test_expired_pending_password_change_is_rejected(self):
        self.initial_login()
        session = self.client.session
        session["pending_until"] = timezone.now().timestamp() - 1
        session.save()
        self.assertEqual(
            self.post(
                "/api/v1/auth/password/initial", {"new_password": "New-Personal!" + self.password}
            ).status_code,
            401,
        )

    def test_retired_mfa_endpoints_are_unavailable(self):
        for path in ("/api/v1/auth/mfa/enroll", "/api/v1/auth/mfa/verify"):
            self.assertEqual(self.post(path).status_code, 404)

    def test_previously_enrolled_user_logs_in_without_legacy_key(self):
        profile = self.user.securityprofile
        profile.mfa_secret = "legacy-encrypted-record"
        profile.save()
        self.assertEqual(self.password_step().status_code, 200)
        self.assertEqual(self.client.get("/api/v1/demo/domains").status_code, 200)

    def test_login_audit_failure_does_not_create_authenticated_session(self):
        with patch("accounts.views.audit.record", side_effect=DatabaseError("internal")):
            self.assertEqual(self.password_step().status_code, 500)
        self.assertEqual(self.client.get("/api/v1/demo/domains").status_code, 401)

    def test_initial_password_audit_failure_rolls_back_password_and_session(self):
        self.initial_login()
        with patch("accounts.views.audit.record", side_effect=DatabaseError("internal")):
            self.assertEqual(
                self.post(
                    "/api/v1/auth/password/initial",
                    {"new_password": "New-Personal!" + self.password},
                ).status_code,
                500,
            )
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(self.password))
        self.assertTrue(self.user.securityprofile.must_change_password)
        self.assertEqual(self.client.get("/api/v1/demo/domains").status_code, 401)

    def test_login_rate_limit_persists_across_browser_sessions(self):
        for _ in range(8):
            client = Client(enforce_csrf_checks=True)
            response = self.post(
                "/api/v1/auth/login",
                {"username": self.user.username, "password": "incorrect"},
                client=client,
            )
            self.assertEqual(response.status_code, 400)
        response = self.password_step()
        self.assertEqual(response.status_code, 429)
        self.assertTrue(AuditEvent.objects.filter(action="auth.rate_limited").exists())

    def test_project_scope_applies_to_lists_counts_search_and_details(self):
        owner, _, _ = create_test_user("scoped-owner", "owner", False)
        item = DemoDomain.objects.get(name="atlas.example")
        ProjectGrant.objects.create(user=owner, project=item.project_scope)
        verified_session(self.client, owner)
        self.assertEqual(self.client.get("/api/v1/demo/domains").json()["count"], 1)
        self.assertEqual(self.client.get("/api/v1/demo/overview").json()["total"], 1)
        self.assertEqual(
            self.client.get("/api/v1/demo/domains", {"q": "bridge"}).json()["count"], 0
        )
        other = DemoDomain.objects.get(name="bridge.example")
        self.assertEqual(self.client.get(f"/api/v1/demo/domains/{other.pk}").status_code, 404)

    def test_no_grants_means_no_assets(self):
        owner, _, _ = create_test_user("empty-owner", "owner", False)
        verified_session(self.client, owner)
        self.assertEqual(self.client.get("/api/v1/demo/domains").json()["count"], 0)

    def security_client(self):
        admin, _, _ = create_test_user("security-user", "security_admin", False)
        client = Client(enforce_csrf_checks=True)
        verified_session(client, admin)
        return admin, client

    def test_permission_change_invalidates_existing_session(self):
        verified_session(self.client, self.user)
        _, admin_client = self.security_client()
        response = self.post(
            f"/api/v1/accounts/{self.user.pk}",
            {"all_projects": False, "project_ids": []},
            client=admin_client,
            method="patch",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.client.get("/api/v1/demo/domains").status_code, 401)

    def test_disabled_account_cannot_use_existing_or_new_session(self):
        verified_session(self.client, self.user)
        _, admin_client = self.security_client()
        self.assertEqual(
            self.post(
                f"/api/v1/accounts/{self.user.pk}",
                {"is_active": False},
                client=admin_client,
                method="patch",
            ).status_code,
            200,
        )
        self.assertEqual(self.client.get("/api/v1/demo/domains").status_code, 401)
        self.assertEqual(self.password_step().status_code, 400)

    def test_audit_and_security_roles_cannot_read_assets(self):
        admin, admin_client = self.security_client()
        self.assertEqual(admin_client.get("/api/v1/demo/domains").status_code, 403)
        auditor, _, _ = create_test_user("audit-user", "auditor", False)
        verified_session(self.client, auditor)
        self.assertEqual(self.client.get("/api/v1/audit").status_code, 200)
        self.assertEqual(self.client.get("/api/v1/demo/domains").status_code, 403)
        self.assertEqual(self.client.get("/api/v1/accounts").status_code, 403)

    def test_self_elevation_and_hidden_fields_are_rejected(self):
        admin, client = self.security_client()
        self.assertEqual(
            self.post(
                f"/api/v1/accounts/{admin.pk}", {"is_active": False}, client=client, method="patch"
            ).status_code,
            403,
        )
        for data in [{"is_superuser": True}, {"role": "security_admin"}, {"mfa_secret": "fake"}]:
            self.assertEqual(
                self.post(
                    f"/api/v1/accounts/{self.user.pk}", data, client=client, method="patch"
                ).status_code,
                400,
            )

    def test_owner_cannot_manage_users_or_read_audit(self):
        verified_session(self.client, self.user)
        self.assertEqual(self.client.get("/api/v1/accounts").status_code, 403)
        self.assertEqual(self.client.get("/api/v1/audit").status_code, 403)

    def test_account_mutation_requires_recent_auth_and_csrf(self):
        admin, client = self.security_client()
        result = client.patch(
            f"/api/v1/accounts/{self.user.pk}",
            data='{"is_active":false}',
            content_type="application/json",
            secure=True,
        )
        self.assertEqual(result.status_code, 403)
        session = client.session
        session["verified_at"] = timezone.now().timestamp() - 301
        session.save()
        self.assertEqual(
            self.post(
                f"/api/v1/accounts/{self.user.pk}",
                {"is_active": False},
                client=client,
                method="patch",
            ).status_code,
            403,
        )

    def test_user_creation_rolls_back_when_audit_fails(self):
        _, client = self.security_client()
        with patch("accounts.views.audit.record", side_effect=DatabaseError("internal")):
            # Obtain CSRF before patching calls: SessionView does not audit.
            result = self.post(
                "/api/v1/accounts", {"username": "new-owner", "role": "owner"}, client=client
            )
        self.assertEqual(result.status_code, 500)
        self.assertFalse(get_user_model().objects.filter(username="new-owner").exists())

    def test_new_owner_gets_only_requested_project_and_one_time_password(self):
        _, client = self.security_client()
        project = Project.objects.first()
        result = self.post(
            "/api/v1/accounts",
            {
                "username": "new-owner",
                "role": "owner",
                "all_projects": True,
                "project_ids": [str(project.pk)],
            },
            client=client,
        )
        self.assertEqual(result.status_code, 201, result.content)
        user = get_user_model().objects.get(username="new-owner")
        self.assertTrue(user.check_password(result.json()["initial_password"]))
        self.assertFalse(user.securityprofile.all_projects)
        self.assertEqual(ProjectGrant.objects.filter(user=user).count(), 1)
        listing = client.get("/api/v1/accounts").json()
        self.assertNotIn(result.json()["initial_password"], json.dumps(listing))

    def test_idle_and_absolute_session_expiry(self):
        for field, offset in [("last_seen", 901), ("verified_at", 8 * 3600 + 1)]:
            verified_session(self.client, self.user)
            session = self.client.session
            session[field] = timezone.now().timestamp() - offset
            session.save()
            self.assertEqual(self.client.get("/api/v1/demo/domains").status_code, 401)

    def test_initial_password_challenge_revoked_by_permission_change(self):
        self.initial_login()
        _, client = self.security_client()
        self.post(
            f"/api/v1/accounts/{self.user.pk}",
            {"all_projects": False},
            client=client,
            method="patch",
        )
        self.assertEqual(
            self.post(
                "/api/v1/auth/password/initial", {"new_password": "New-Personal!" + self.password}
            ).status_code,
            401,
        )

    def test_auth_throttle_cleanup_preserves_current_windows(self):
        AuthThrottle.objects.create(key="old", window_start=timezone.now() - timedelta(days=2))
        AuthThrottle.objects.create(key="new", window_start=timezone.now())
        call_command("prune_auth_throttles", stdout=io.StringIO())
        self.assertFalse(AuthThrottle.objects.filter(pk="old").exists())
        self.assertTrue(AuthThrottle.objects.filter(pk="new").exists())


@override_settings(ENABLE_DEMO=True, APP_ENV="test")
class SessionDemoFlagTests(TransactionTestCase):
    """The client picks its landing page from this flag, so it must track the settings."""

    def setUp(self):
        self.user, self.password, _ = create_test_user(username="flag-user")
        self.client = Client(enforce_csrf_checks=True)
        verified_session(self.client, self.user)

    def flag(self):
        return self.client.get("/api/v1/auth/session", secure=True).json()["user"]["demo_enabled"]

    def test_demo_flag_follows_settings(self):
        self.assertTrue(self.flag())
        with override_settings(ENABLE_DEMO=False):
            self.assertFalse(self.flag())
        with override_settings(APP_ENV="production"):
            self.assertFalse(self.flag())
