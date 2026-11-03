import hashlib
import hmac
import json
import secrets
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock, patch

from django.test import SimpleTestCase, TransactionTestCase, override_settings
from inventory.models import Project

from .models import CloudAccount
from .provider import (
    PAGE_SIZE,
    SyncError,
    TencentDomains,
    parse_tencent_page,
    read_credentials,
    snapshot,
    tc3_authorization,
    tencent_observation,
)
from .service import provider_for

REQUEST_ID = "7d5f2a1c-0b4e-4c3a-9f1d-2e3b4c5d6e7f"


def row(name="alpha.example", **values):
    return {
        "DomainName": name,
        "DomainId": "domain-12345678",
        "AutoRenew": 1,
        "CreationDate": "2024-01-02 03:04:05",
        "ExpirationDate": "2030-01-01 00:00:00",
        "BuyStatus": "ok",
        **values,
    }


def body(rows, total=None, request_id=REQUEST_ID, error=None):
    response = {"RequestId": request_id}
    if error is not None:
        response["Error"] = error
    else:
        response["DomainSet"] = rows
        response["TotalCount"] = len(rows) if total is None else total
    return {"Response": response}


def sdk_reference_signature(secret_key, date, service, string_to_sign):
    """Verbatim transcription of tencentcloud.common.sign.Sign.sign_tc3 from the official SDK."""

    def _hmac_sha256(key, msg):
        return hmac.new(key, msg.encode("utf-8"), hashlib.sha256)

    k_date = _hmac_sha256(("TC3" + secret_key).encode("utf-8"), date)
    k_service = _hmac_sha256(k_date.digest(), service)
    k_signing = _hmac_sha256(k_service.digest(), "tc3_request")
    return _hmac_sha256(k_signing.digest(), string_to_sign).hexdigest()


def make_provider():
    """A client with distinct random SecretId and SecretKey; only the key must stay private."""
    key = secrets.token_urlsafe(24)
    with patch(
        "cloudsync.provider.read_credentials",
        return_value={"secret_id": "AKID" + secrets.token_hex(16), "secret_key": key},
    ):
        return TencentDomains("tc"), key


class TencentSignatureTests(SimpleTestCase):
    def test_signature_matches_the_official_sdk_algorithm(self):
        secret_id = "AKIDexample00000000000000000000000000"
        secret_key = "examplesecretkey0000000000000000"
        payload = json.dumps({"Offset": 0, "Limit": 50}).encode("utf-8")
        timestamp = 1551113065
        header = tc3_authorization(
            secret_id,
            secret_key,
            "domain.tencentcloudapi.com",
            "application/json",
            payload,
            timestamp,
            "domain",
        )
        # Rebuild the string to sign the way abstract_client._get_tc3_signature does.
        date = datetime.fromtimestamp(timestamp, UTC).strftime("%Y-%m-%d")
        canonical_request = (
            "POST\n/\n\ncontent-type:application/json\nhost:domain.tencentcloudapi.com\n\n"
            "content-type;host\n" + hashlib.sha256(payload).hexdigest()
        )
        digest = hashlib.sha256(canonical_request.encode("utf-8")).hexdigest()
        string_to_sign = f"TC3-HMAC-SHA256\n{timestamp}\n{date}/domain/tc3_request\n{digest}"
        expected = sdk_reference_signature(secret_key, date, "domain", string_to_sign)
        self.assertEqual(date, "2019-02-25")
        self.assertEqual(
            header,
            f"TC3-HMAC-SHA256 Credential={secret_id}/{date}/domain/tc3_request, "
            f"SignedHeaders=content-type;host, Signature={expected}",
        )
        self.assertNotIn(secret_key, header)


class TencentParsingTests(SimpleTestCase):
    def test_rows_map_to_observations(self):
        item = tencent_observation(row())
        self.assertEqual(
            (
                item.name,
                item.instance_id,
                str(item.expires_on),
                str(item.registered_on),
                item.auto_renew,
                item.domain_status,
            ),
            ("alpha.example", "domain-12345678", "2030-01-01", "2024-01-02", True, "ok"),
        )
        self.assertFalse(tencent_observation(row(AutoRenew=2)).auto_renew)
        self.assertFalse(tencent_observation(row(AutoRenew=0)).auto_renew)
        self.assertIsNone(tencent_observation(row(AutoRenew=None)).auto_renew)
        self.assertIsNone(tencent_observation(row(ExpirationDate="")).expires_on)
        self.assertTrue(tencent_observation(row("例子.中国")).name.startswith("xn--"))

    def test_malformed_rows_are_rejected(self):
        cases = [
            {"AutoRenew": 3},
            {"AutoRenew": "1"},
            {"ExpirationDate": "2030/01/01"},
            {"ExpirationDate": 20300101},
            {"DomainName": "https://not-a-domain.example"},
            {"BuyStatus": "x" * 41},
        ]
        for values in cases:
            with self.subTest(values=values), self.assertRaises(SyncError):
                tencent_observation(row(**values))

    def test_paging_uses_offset_and_total(self):
        first = parse_tencent_page(body([row(), row("beta.example")], total=3), 1)
        self.assertEqual((first.total, first.more, len(first.rows)), (3, True, 2))
        last = parse_tencent_page(body([row("gamma.example")], total=3), 2)
        self.assertFalse(last.more)
        self.assertEqual(last.request_id, REQUEST_ID)
        self.assertEqual(parse_tencent_page(body([]), 1).rows, [])
        malformed = [
            {"Response": {}},
            body([row()], total="1"),
            body([row()], request_id=""),
            {"Response": {"DomainSet": [], "TotalCount": 0}},
            body([], total=5),
            {
                "Response": {
                    "DomainSet": [row()] * (PAGE_SIZE + 1),
                    "TotalCount": 60,
                    "RequestId": REQUEST_ID,
                }
            },
        ]
        for payload in malformed:
            with self.subTest(payload=str(payload)[:60]), self.assertRaises(SyncError):
                parse_tencent_page(payload, 1)

    def test_error_codes_map_to_sync_errors(self):
        cases = [
            ("AuthFailure.SecretIdNotFound", "access_denied"),
            ("UnauthorizedOperation", "access_denied"),
            ("RequestLimitExceeded", "provider_unavailable"),
            ("InternalError", "provider_unavailable"),
            ("InvalidParameter", "provider_rejected"),
        ]
        for code, expected in cases:
            with self.subTest(code=code), self.assertRaises(SyncError) as caught:
                parse_tencent_page(body([], error={"Code": code, "Message": "x"}), 1)
            self.assertEqual(caught.exception.code, expected)

    def test_snapshot_consumes_tencent_pages(self):
        provider = Mock()
        provider.page.side_effect = [
            parse_tencent_page(body([row()], total=2), 1),
            parse_tencent_page(body([row("beta.example")], total=2), 2),
        ]
        items = snapshot(provider, Mock(), Mock())
        self.assertEqual([item.name for item in items], ["alpha.example", "beta.example"])


class TencentClientTests(SimpleTestCase):
    def test_request_shape_and_payload(self):
        provider, _ = make_provider()
        captured = {}

        def fake_request(payload):
            captured["payload"] = payload
            return 200, json.dumps(body([row()])).encode("utf-8")

        with patch.object(provider, "request", side_effect=fake_request):
            page = provider.page(2, Mock())
        self.assertEqual(captured["payload"], {"Offset": PAGE_SIZE, "Limit": PAGE_SIZE})
        self.assertEqual(page.rows[0].name, "alpha.example")

    def test_headers_carry_tc3_signature_and_target_the_domain_endpoint(self):
        provider, key = make_provider()
        with patch("cloudsync.provider.http.client.HTTPSConnection") as connection_class:
            connection = connection_class.return_value
            connection.getresponse.return_value = Mock(
                status=200, read=Mock(return_value=json.dumps(body([])).encode("utf-8"))
            )
            status, _ = provider.request({"Offset": 0, "Limit": PAGE_SIZE})
        self.assertEqual(status, 200)
        self.assertEqual(connection_class.call_args.args[0], "domain.tencentcloudapi.com")
        method, path = connection.request.call_args.args[:2]
        headers = connection.request.call_args.kwargs["headers"]
        self.assertEqual((method, path), ("POST", "/"))
        self.assertEqual(headers["X-TC-Action"], "DescribeDomainNameList")
        self.assertEqual(headers["X-TC-Version"], "2018-08-08")
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertTrue(headers["Authorization"].startswith("TC3-HMAC-SHA256 Credential=AKID"))
        self.assertNotIn("X-TC-Region", headers)
        self.assertNotIn("X-TC-Token", headers)
        self.assertNotIn(key, headers["Authorization"])
        connection.close.assert_called_once()

    def test_transient_failures_retry_then_fail_without_echoing_secrets(self):
        provider, key = make_provider()
        with (
            patch.object(provider, "request", return_value=(503, b"")) as call,
            patch("cloudsync.provider.time.sleep") as sleep,
        ):
            with self.assertRaises(SyncError) as caught:
                provider.page(1, Mock())
        self.assertEqual(
            (call.call_count, sleep.call_count, caught.exception.code),
            (3, 2, "provider_unavailable"),
        )
        self.assertNotIn(key, str(caught.exception))

    def test_rate_limit_body_retries_while_auth_errors_do_not(self):
        provider, _ = make_provider()
        limited = json.dumps(
            body([], error={"Code": "RequestLimitExceeded", "Message": "slow down"})
        ).encode("utf-8")
        ok = json.dumps(body([row()])).encode("utf-8")
        with (
            patch.object(provider, "request", side_effect=[(200, limited), (200, ok)]),
            patch("cloudsync.provider.time.sleep"),
        ):
            self.assertEqual(provider.page(1, Mock()).rows[0].name, "alpha.example")
        denied = json.dumps(
            body([], error={"Code": "AuthFailure.SignatureFailure", "Message": "no"})
        ).encode("utf-8")
        with patch.object(provider, "request", return_value=(401, denied)) as call:
            with self.assertRaises(SyncError) as caught:
                provider.page(1, Mock())
        self.assertEqual((caught.exception.code, call.call_count), ("access_denied", 1))

    def test_connection_errors_and_garbage_bodies(self):
        provider, _ = make_provider()
        with (
            patch.object(provider, "request", side_effect=OSError("timed out")),
            patch("cloudsync.provider.time.sleep"),
        ):
            with self.assertRaises(SyncError) as caught:
                provider.page(1, Mock())
        self.assertEqual(caught.exception.code, "provider_unavailable")
        with patch.object(provider, "request", return_value=(403, b"<html>denied</html>")):
            with self.assertRaises(SyncError) as caught:
                provider.page(1, Mock())
        self.assertEqual(caught.exception.code, "provider_rejected")
        with patch.object(provider, "request", return_value=(200, b"not json")):
            with self.assertRaises(SyncError) as caught:
                provider.page(1, Mock())
        self.assertEqual(caught.exception.code, "invalid_snapshot")


class TencentCredentialTests(SimpleTestCase):
    def test_vendor_schema_is_enforced(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            override_settings(CLOUD_CREDENTIALS_DIR=folder),
        ):
            key = secrets.token_urlsafe(24)
            path = Path(folder) / "tc.json"
            path.write_text(json.dumps({"secret_id": key, "secret_key": key, "token": "t"}))
            self.assertEqual(read_credentials("tc", "tencent")["secret_key"], key)
            with self.assertRaises(SyncError):
                read_credentials("tc", "aliyun")
            path.write_text(json.dumps({"access_key_id": key, "access_key_secret": key}))
            with self.assertRaises(SyncError):
                read_credentials("tc", "tencent")
            with self.assertRaises(SyncError):
                read_credentials("tc", "unknown-vendor")


class ProviderFactoryTests(TransactionTestCase):
    def test_factory_picks_the_registered_vendor(self):
        project = Project.objects.create(name="Vendor project")
        CloudAccount.objects.create(
            slug="ali", name="A", provider="aliyun", default_project=project
        )
        CloudAccount.objects.create(
            slug="tc", name="T", provider="tencent", default_project=project
        )
        with (
            patch("cloudsync.service.AliyunDomains") as aliyun,
            patch("cloudsync.service.TencentDomains") as tencent,
        ):
            provider_for("ali")
            provider_for("tc")
        aliyun.assert_called_once_with("ali")
        tencent.assert_called_once_with("tc")
