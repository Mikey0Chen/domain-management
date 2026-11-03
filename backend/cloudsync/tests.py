import io
import json
import secrets
import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from accounts.models import ProjectGrant
from accounts.test_helpers import create_test_user, verified_session
from django.core.management import call_command
from django.db import DatabaseError, close_old_connections, connections
from django.test import Client, SimpleTestCase, TransactionTestCase, override_settings
from django.utils import timezone
from inventory.models import AuditEvent, Project

from .models import CloudAccount, DomainAsset, SyncRun
from .provider import (
    AliyunDomains,
    SyncError,
    observation,
    parse_aliyun_page,
    read_credentials,
    snapshot,
)
from .service import claim, commit_snapshot, run_next


def raw(name="alpha.example", **values):
    return {
        "DomainName": name,
        "InstanceId": "test-instance",
        "ExpirationDateLong": 1893456000000,
        "DomainStatus": "3",
        **values,
    }


def response(rows, total=None, more=False):
    return {
        "Data": {"Domain": rows},
        "TotalItemNum": len(rows) if total is None else total,
        "NextPage": more,
        "RequestId": str(uuid.uuid4()),
    }


def source(*bodies):
    # Bodies are raw Aliyun responses or exceptions. Parsing happens inside page(), so malformed
    # bodies surface through snapshot() exactly as they would from the real client.
    queue = list(bodies)

    def page(number, pulse):
        body = queue.pop(0)
        if isinstance(body, Exception):
            raise body
        return parse_aliyun_page(body)

    provider = Mock()
    provider.page.side_effect = page
    return provider


class ProviderTests(SimpleTestCase):
    def test_multiple_pages_and_unknown_fields(self):
        provider = source(
            response([raw()], total=2, more=True), response([raw("beta.example")], total=2)
        )
        items = snapshot(provider, Mock(), Mock())
        self.assertEqual(len(items), 2)
        self.assertIsNone(items[0].auto_renew)
        self.assertIsNone(items[0].registered_on)
        self.assertEqual(str(items[0].expires_on), "2030-01-01")

    def test_repeated_truncated_changing_and_malformed_pages_are_rejected(self):
        cases = [
            source(response([raw()], total=2, more=True), response([raw()], total=2)),
            source(response([raw()], total=2)),
            source(response([raw()], total=2, more=True), response([raw("beta.example")], total=3)),
            source(response([], total=2, more=True)),
            source({"TotalItemNum": 0, "NextPage": False}),
            source(response([raw(AutoRenewEnabled="true")])),
            source(response([raw("https://not-a-domain.example")])),
            source(response([raw(ExpirationDateLong=True)])),
        ]
        for provider in cases:
            with self.subTest(), self.assertRaises(SyncError):
                snapshot(provider, Mock(), Mock())

    def test_idn_and_missing_date_remain_explicit(self):
        item = observation(raw("例子.中国", ExpirationDateLong=None))
        self.assertTrue(item.name.startswith("xn--"))
        self.assertIsNone(item.expires_on)

    def test_empty_complete_snapshot_is_distinct_from_malformed_payload(self):
        self.assertEqual(snapshot(source(response([])), Mock(), Mock()), [])

    def test_credentials_require_explicit_files_and_reject_paths_and_symlinks(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            override_settings(CLOUD_CREDENTIALS_DIR=folder),
        ):
            with self.assertRaises(SyncError) as caught:
                read_credentials("missing")
            self.assertEqual(caught.exception.code, "credentials_missing")
            with self.assertRaises(SyncError):
                read_credentials("../escape")
            key = secrets.token_urlsafe(24)
            target = Path(folder) / "connection.json"
            target.write_text(json.dumps({"access_key_id": key, "access_key_secret": key}))
            self.assertTrue(read_credentials("connection")["access_key_id"] == key)
            (Path(folder) / "linked.json").symlink_to(target)
            with self.assertRaises(SyncError):
                read_credentials("linked")
            target.write_text(json.dumps({"access_key_id": key, "endpoint": "http://127.0.0.1"}))
            with self.assertRaises(SyncError) as caught:
                read_credentials("connection")
            self.assertNotIn(key, str(caught.exception))

    def test_official_sdk_request_is_read_only_and_tls_validation_is_enabled(self):
        key = secrets.token_urlsafe(24)
        with patch(
            "cloudsync.provider.read_credentials",
            return_value={"access_key_id": key, "access_key_secret": key},
        ):
            provider = AliyunDomains("test")
        with patch.object(
            provider.client, "call_api", return_value={"statusCode": 200, "body": response([raw()])}
        ) as call:
            page = provider.page(1, Mock())
        params, request, runtime = call.call_args.args
        self.assertEqual(params.action, "QueryDomainList")
        self.assertEqual(params.protocol, "HTTPS")
        self.assertEqual(request.query["PageNum"], "1")
        self.assertFalse(runtime.ignore_ssl)
        self.assertFalse(runtime.autoretry)
        self.assertEqual(provider.client._endpoint, "domain.aliyuncs.com")
        self.assertEqual(page.rows[0].name, "alpha.example")

    def test_sdk_throttling_retries_are_bounded_and_errors_do_not_echo_secrets(self):
        key = secrets.token_urlsafe(24)
        with patch(
            "cloudsync.provider.read_credentials",
            return_value={"access_key_id": key, "access_key_secret": key},
        ):
            provider = AliyunDomains("test")
        error = Exception(key)
        error.code = "Throttling.User"
        with (
            patch.object(
                provider.client, "query_domain_list_with_options", side_effect=error
            ) as call,
            patch("cloudsync.provider.time.sleep") as sleep,
        ):
            with self.assertRaises(SyncError) as caught:
                provider.page(1, Mock())
        self.assertEqual(call.call_count, 3)
        self.assertEqual(sleep.call_count, 2)
        self.assertNotIn(key, str(caught.exception))


@override_settings(ENABLE_CLOUD_SYNC=True)
class SyncTests(TransactionTestCase):
    def setUp(self):
        self.project = Project.objects.create(name="Cloud project")
        self.account = CloudAccount.objects.create(
            slug="test", name="Test account", default_project=self.project, enabled=True
        )

    def execute(self, provider):
        return run_next(lambda slug: provider)

    def test_complete_sync_retains_local_ownership_on_subsequent_runs(self):
        self.execute(source(response([raw()])))
        item = DomainAsset.objects.get()
        other = Project.objects.create(name="Assigned project")
        item.owner, item.purpose, item.project_scope = "Owner", "Purpose", other
        item.save()
        self.account.next_sync_at = timezone.now()
        self.account.save()
        self.execute(source(response([raw(AutoRenewEnabled=False)])))
        item.refresh_from_db()
        self.assertEqual(
            (item.owner, item.purpose, item.project_scope_id), ("Owner", "Purpose", other.pk)
        )
        self.assertFalse(item.auto_renew)
        self.assertEqual(DomainAsset.objects.count(), 1)
        self.assertEqual(SyncRun.objects.filter(status="success").count(), 2)

    def test_failure_mid_pagination_preserves_last_success_and_all_assets(self):
        self.execute(source(response([raw()])))
        before = DomainAsset.objects.get().last_seen_at
        self.account.refresh_from_db()
        last_success = self.account.last_success_at
        self.account.next_sync_at = timezone.now()
        self.account.save()
        self.execute(
            source(
                response([raw("new.example")], total=2, more=True),
                SyncError("provider_unavailable"),
            )
        )
        self.assertEqual(DomainAsset.objects.get().last_seen_at, before)
        self.assertEqual(SyncRun.objects.first().status, "failed")
        self.account.refresh_from_db()
        self.assertEqual(self.account.last_success_at, last_success)

    def test_missing_assets_are_retained_for_review_and_can_reappear(self):
        self.execute(source(response([raw()])))
        for rows, missing in [([], True), ([raw()], False)]:
            CloudAccount.objects.filter(pk=self.account.pk).update(next_sync_at=timezone.now())
            self.execute(source(response(rows)))
            self.assertEqual(DomainAsset.objects.count(), 1)
            self.assertEqual(DomainAsset.objects.get().missing_since is not None, missing)

    def test_audit_failure_rolls_back_asset_snapshot(self):
        run = claim()
        with patch(
            "cloudsync.service.AuditEvent.objects.create", side_effect=DatabaseError("internal")
        ):
            with self.assertRaises(DatabaseError):
                commit_snapshot(run.pk, [observation(raw())])
        self.assertFalse(DomainAsset.objects.exists())
        self.account.refresh_from_db()
        self.assertIsNone(self.account.last_success_at)
        run.refresh_from_db()
        self.assertEqual(run.status, "running")

    def test_lease_recovery_fences_old_worker(self):
        old = claim()
        SyncRun.objects.filter(pk=old.pk).update(lease_until=timezone.now() - timedelta(seconds=1))
        replacement = claim()
        with self.assertRaises(SyncError):
            commit_snapshot(old.pk, [observation(raw("old.example"))])
        commit_snapshot(replacement.pk, [observation(raw())])
        self.assertEqual(DomainAsset.objects.get().name, "alpha.example")
        old.refresh_from_db()
        self.assertEqual(old.error_code, "worker_interrupted")

    def test_parallel_workers_only_claim_one_job(self):
        def take():
            close_old_connections()
            try:
                result = claim()
                return result.pk if result else None
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: take(), range(2)))
        self.assertEqual(sum(value is not None for value in results), 1)
        self.assertEqual(SyncRun.objects.count(), 1)

    def test_disabled_connection_cannot_commit(self):
        run = claim()
        CloudAccount.objects.filter(pk=self.account.pk).update(enabled=False)
        with self.assertRaises(SyncError):
            commit_snapshot(run.pk, [observation(raw())])
        self.assertFalse(DomainAsset.objects.exists())

    def test_global_switch_never_calls_provider(self):
        factory = Mock()
        with override_settings(ENABLE_CLOUD_SYNC=False):
            self.assertFalse(run_next(factory))
        factory.assert_not_called()

    def test_unknown_provider_errors_are_redacted(self):
        key = secrets.token_urlsafe(24)
        provider = source(Exception(key))
        self.execute(provider)
        self.assertEqual(SyncRun.objects.get().error_code, "internal_error")
        self.assertNotIn(key, json.dumps(list(AuditEvent.objects.values()), default=str))


@override_settings(ENABLE_CLOUD_SYNC=True)
class CloudAccessTests(TransactionTestCase):
    def setUp(self):
        self.project = Project.objects.create(name="Visible")
        self.other_project = Project.objects.create(name="Hidden")
        self.account = CloudAccount.objects.create(
            slug="test", name="Account", default_project=self.project, enabled=True
        )
        self.visible = DomainAsset.objects.create(
            account=self.account,
            project_scope=self.project,
            name="visible.example",
            last_seen_at=timezone.now(),
        )
        self.hidden = DomainAsset.objects.create(
            account=self.account,
            project_scope=self.other_project,
            name="hidden.example",
            last_seen_at=timezone.now(),
        )
        self.user, _, _ = create_test_user("owner", "owner", False)
        ProjectGrant.objects.create(user=self.user, project=self.project)
        verified_session(self.client, self.user)

    def test_scope_applies_to_list_totals_search_and_details(self):
        data = self.client.get("/api/v1/cloud/assets").json()
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["overview"]["total"], 1)
        self.assertEqual(data["overview"]["unknown"], 1)
        self.assertEqual(
            self.client.get("/api/v1/cloud/assets", {"q": "hidden"}).json()["count"], 0
        )
        self.assertEqual(self.client.get(f"/api/v1/cloud/assets/{self.hidden.pk}").status_code, 404)
        self.assertEqual(
            self.client.get(f"/api/v1/cloud/assets/{self.visible.pk}").status_code, 200
        )

    def test_scope_owner_cannot_enumerate_connections_or_trigger_jobs(self):
        self.assertEqual(self.client.get("/api/v1/cloud/accounts").status_code, 403)
        self.assertEqual(
            self.client.post(f"/api/v1/cloud/accounts/{self.account.pk}/runs").status_code, 403
        )
        self.assertFalse(SyncRun.objects.exists())

    def test_security_and_audit_roles_have_no_cloud_asset_access(self):
        for role in ("security_admin", "auditor"):
            user, _, _ = create_test_user(role, role, False)
            verified_session(self.client, user)
            self.assertEqual(self.client.get("/api/v1/cloud/assets").status_code, 403)
            self.assertEqual(self.client.get("/api/v1/cloud/accounts").status_code, 403)

    def test_manual_queue_is_idempotent_and_does_not_call_cloud_in_api(self):
        user, _, _ = create_test_user("cloud-admin")
        verified_session(self.client, user)
        with patch("cloudsync.provider.AliyunDomains.page") as page:
            first = self.client.post(f"/api/v1/cloud/accounts/{self.account.pk}/runs")
            second = self.client.post(f"/api/v1/cloud/accounts/{self.account.pk}/runs")
        self.assertEqual(first.status_code, 202)
        self.assertEqual(first.json()["id"], second.json()["id"])
        self.assertEqual(SyncRun.objects.count(), 1)
        page.assert_not_called()

    def test_queue_requires_csrf_and_rejects_extra_fields(self):
        user, _, _ = create_test_user("cloud-admin")
        client = Client(enforce_csrf_checks=True)
        verified_session(client, user)
        url = f"/api/v1/cloud/accounts/{self.account.pk}/runs"
        self.assertEqual(client.post(url).status_code, 403)
        verified_session(self.client, user)
        self.assertEqual(self.client.post(url, {"endpoint": "http://localhost"}).status_code, 400)

    def test_anonymous_cloud_access_is_denied(self):
        self.assertEqual(Client().get("/api/v1/cloud/assets").status_code, 401)

    def test_global_disabled_state_blocks_manual_queue(self):
        user, _, _ = create_test_user("cloud-admin")
        verified_session(self.client, user)
        with override_settings(ENABLE_CLOUD_SYNC=False):
            self.assertEqual(
                self.client.post(f"/api/v1/cloud/accounts/{self.account.pk}/runs").status_code, 403
            )


class ProviderFieldTests(TransactionTestCase):
    """A connection names its vendor; everything downstream of the snapshot stays vendor-neutral."""

    def test_register_cloud_records_the_vendor_and_defaults_to_aliyun(self):
        project = Project.objects.create(name="Vendor project")
        call_command(
            "register_cloud",
            "ali-one",
            "--name",
            "A",
            "--project",
            project.name,
            stdout=io.StringIO(),
        )
        call_command(
            "register_cloud",
            "tc-one",
            "--name",
            "T",
            "--project",
            project.name,
            "--provider",
            "tencent",
            stdout=io.StringIO(),
        )
        self.assertEqual(CloudAccount.objects.get(slug="ali-one").provider, "aliyun")
        tencent = CloudAccount.objects.get(slug="tc-one")
        self.assertEqual((tencent.provider, tencent.get_provider_display()), ("tencent", "腾讯云"))
        event = AuditEvent.objects.get(action="cloud.account_registered", object_id=str(tencent.pk))
        self.assertEqual(event.changes["provider"], "tencent")

    def test_connection_payloads_expose_the_vendor(self):
        project = Project.objects.create(name="Vendor project")
        CloudAccount.objects.create(
            slug="tc-two", name="腾讯测试", provider="tencent", default_project=project
        )
        user, _, _ = create_test_user(username="vendor-admin", role="system_admin")
        client = Client(enforce_csrf_checks=True)
        verified_session(client, user)
        accounts = client.get("/api/v1/cloud/accounts", secure=True).json()["results"]
        self.assertEqual(
            [(item["provider"], item["provider_label"]) for item in accounts],
            [("tencent", "腾讯云")],
        )
        ops = client.get("/api/v1/ops/status", secure=True).json()["sync"]["accounts"]
        self.assertEqual(ops[0]["provider_label"], "腾讯云")


class DuplicateNameTests(TransactionTestCase):
    def test_same_name_under_two_vendors_is_flagged_not_merged(self):
        project = Project.objects.create(name="Vendor project")
        aliyun = CloudAccount.objects.create(
            slug="ali-dup", name="阿里", provider="aliyun", default_project=project
        )
        tencent = CloudAccount.objects.create(
            slug="tc-dup", name="腾讯", provider="tencent", default_project=project
        )
        now = timezone.now()
        for account, name in (
            (aliyun, "shared.example"),
            (tencent, "shared.example"),
            (tencent, "only-tencent.example"),
        ):
            DomainAsset.objects.create(
                account=account, project_scope=project, name=name, last_seen_at=now
            )
        user, _, _ = create_test_user(username="dup-admin")
        client = Client(enforce_csrf_checks=True)
        verified_session(client, user)
        rows = client.get("/api/v1/cloud/assets", secure=True).json()["results"]
        flags = {(row["name"], row["provider_label"]): row["duplicate_name"] for row in rows}
        self.assertEqual(
            flags,
            {
                ("shared.example", "阿里云"): True,
                ("shared.example", "腾讯云"): True,
                ("only-tencent.example", "腾讯云"): False,
            },
        )
        shared = DomainAsset.objects.get(account=tencent, name="shared.example")
        detail = client.get(f"/api/v1/cloud/assets/{shared.pk}", secure=True).json()["result"]
        self.assertTrue(detail["duplicate_name"])
