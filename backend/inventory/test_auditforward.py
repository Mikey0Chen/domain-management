"""Audit forwarding queue, sinks and retry behaviour."""

import json
import ssl
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from inventory import auditforward
from inventory.models import AuditEvent, AuditForward


class ConnectionRefused(OSError):
    """A transport error that is not a TLS failure."""


SINK_SETTINGS = {
    "AUDIT_SINK": "syslog",
    "AUDIT_SINK_ADDRESS": "logs.example.internal:6514",
    "AUDIT_SINK_URL": "",
}


def enqueue():
    """Create an audit event and return the forwarding row its post_save signal queued."""
    return AuditForward.objects.get(event=make_event())


def make_event(action="test.event", **extra):
    fields = {
        "actor": "tester",
        "action": action,
        "object_type": "test",
        "object_id": "1",
        "changes": {"note": "变更"},
    }
    fields.update(extra)
    return AuditEvent.objects.create(**fields)


class EnqueueTests(TestCase):
    def test_events_are_queued_only_while_a_sink_is_configured(self):
        event = make_event()
        self.assertFalse(AuditForward.objects.filter(event=event).exists())
        with override_settings(**SINK_SETTINGS):
            queued = make_event("test.with-sink")
        forward = AuditForward.objects.get(event=queued)
        self.assertEqual((forward.sink, forward.status, forward.attempts), ("syslog", "pending", 0))
        self.assertEqual(AuditForward.objects.count(), 1)

    def test_payload_carries_the_event_id_for_sink_side_deduplication(self):
        event = make_event(request_id=None)
        data = json.loads(auditforward.payload_bytes(event))
        self.assertEqual(data["event_id"], str(event.id))
        self.assertEqual(data["action"], "test.event")
        self.assertEqual(data["changes"], {"note": "变更"})
        self.assertIsNone(data["request_id"])


class SyslogSinkTests(TestCase):
    @override_settings(**SINK_SETTINGS)
    def test_frame_is_rfc5424_with_json_message(self):
        event = make_event()
        frame = auditforward.syslog_frame(event)
        self.assertTrue(frame.startswith(b"<110>1 "))
        self.assertTrue(frame.endswith(b"\n"))
        payload = json.loads(frame.split(b" ", 7)[7].decode("utf-8"))
        self.assertEqual(payload["event_id"], str(event.id))

    @override_settings(**SINK_SETTINGS)
    def test_successful_delivery_marks_sent_and_writes_no_audit_event(self):
        forward = enqueue()
        before = AuditEvent.objects.count()
        connection = MagicMock()
        with patch("inventory.auditforward.socket.create_connection", return_value=connection):
            self.assertTrue(auditforward.deliver_next())
        connection.__enter__().sendall.assert_called_once()
        forward.refresh_from_db()
        self.assertEqual(forward.status, "sent")
        self.assertIsNotNone(forward.delivered_at)
        # A successful forward must not audit itself; that would queue an event per event.
        self.assertEqual(AuditEvent.objects.count(), before)

    @override_settings(**SINK_SETTINGS)
    def test_unreachable_sink_schedules_a_retry_and_audits_once(self):
        forward = enqueue()
        with patch(
            "inventory.auditforward.socket.create_connection", side_effect=OSError("refused")
        ):
            self.assertTrue(auditforward.deliver_next())
        forward.refresh_from_db()
        self.assertEqual((forward.status, forward.attempts), ("pending", 1))
        self.assertEqual(forward.last_error_code, "sink_unreachable")
        event = AuditEvent.objects.get(action="audit.forward_retry_scheduled")
        self.assertEqual(event.changes["event_id"], str(forward.event_id))
        # The retry audit event itself is queued for forwarding like any other event.
        self.assertTrue(AuditForward.objects.filter(event=event).exists())

    @override_settings(**SINK_SETTINGS)
    def test_exhausted_attempts_park_the_row_and_the_command_requeues_it(self):
        forward = enqueue()
        now = timezone.now()
        for index in range(auditforward.MAX_ATTEMPTS):
            with patch(
                "inventory.auditforward.socket.create_connection", side_effect=OSError("refused")
            ):
                auditforward.deliver_next(now + timedelta(days=index))
        forward.refresh_from_db()
        self.assertEqual((forward.status, forward.attempts), ("failed", auditforward.MAX_ATTEMPTS))
        self.assertTrue(AuditEvent.objects.filter(action="audit.forward_failed").exists())
        call_command("retry_auditforward", stdout=Mock())
        forward.refresh_from_db()
        self.assertEqual((forward.status, forward.attempts), ("pending", 0))

    @override_settings(**SINK_SETTINGS)
    def test_interrupted_send_is_requeued_not_parked(self):
        forward = enqueue()
        AuditForward.objects.filter(pk=forward.pk).update(
            status="sending", lease_until=timezone.now() - timedelta(minutes=1)
        )
        forward.refresh_from_db()
        self.assertFalse(auditforward.deliver_next())
        forward.refresh_from_db()
        self.assertEqual((forward.status, forward.attempts), ("pending", 1))
        self.assertEqual(forward.last_error_code, "worker_interrupted")

    @override_settings(**SINK_SETTINGS)
    def test_unknown_sink_in_the_row_fails_permanently(self):
        # A row whose sink name is no longer supported parks immediately instead of retrying.
        forward = enqueue()
        AuditForward.objects.filter(pk=forward.pk).update(sink="pigeon")
        auditforward.deliver_next()
        forward.refresh_from_db()
        self.assertEqual((forward.status, forward.last_error_code), ("failed", "sink_invalid"))

    @override_settings(**SINK_SETTINGS)
    def test_udp_is_not_used_for_syslog(self):
        # The sink contract is RFC 5424 over TCP; guard the transport choice explicitly.
        forward = enqueue()
        with patch(
            "inventory.auditforward.socket.create_connection",
            side_effect=TimeoutError("timed out"),
        ) as connector:
            auditforward.deliver_next()
        connector.assert_called_once_with(("logs.example.internal", 6514), timeout=10)
        forward.refresh_from_db()
        self.assertEqual(forward.last_error_code, "sink_unreachable")


@override_settings(AUDIT_SINK="http", AUDIT_SINK_URL="https://logs.example.internal/audit")
def fake_connection(status=200, error=None):
    """Stand-in for http.client.HTTPSConnection that records what the sink was sent."""
    created = []

    class Connection:
        def __init__(self, host, port, timeout=None, context=None):
            self.host, self.port = host, port
            self.timeout, self.context = timeout, context
            self.requested = None
            created.append(self)

        def request(self, method, path, body=None, headers=None):
            if error is not None:
                raise error
            self.requested = (method, path, body, headers)

        def getresponse(self):
            response = Mock()
            response.status = status
            response.read = Mock(return_value=b"")
            return response

        def close(self):
            pass

    return Connection, created


@override_settings(AUDIT_SINK="http", AUDIT_SINK_URL="https://logs.example.internal/audit")
class HttpSinkTests(TestCase):
    def test_success_posts_json_with_event_id_header(self):
        forward = enqueue()
        connection_class, created = fake_connection(200)
        with patch("inventory.auditforward.http.client.HTTPSConnection", connection_class):
            self.assertTrue(auditforward.deliver_next())
        connection = created[0]
        method, path, body, headers = connection.requested
        self.assertEqual((method, path), ("POST", "/audit"))
        self.assertEqual(connection.host, "logs.example.internal")
        self.assertEqual(connection.port, 443)
        self.assertEqual(connection.timeout, auditforward.HTTP_TIMEOUT_SECONDS)
        self.assertIsInstance(connection.context, ssl.SSLContext)
        self.assertEqual(headers["X-Audit-Event-Id"], str(forward.event_id))
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(json.loads(body)["event_id"], str(forward.event_id))
        forward.refresh_from_db()
        self.assertEqual(forward.status, "sent")

    def test_bearer_token_is_read_from_the_credentials_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sink.json"
            path.write_text(json.dumps({"token": "s3cret-token"}))
            with override_settings(AUDIT_CREDENTIALS_DIR=folder):
                forward = enqueue()
                connection_class, created = fake_connection(202)
                with patch("inventory.auditforward.http.client.HTTPSConnection", connection_class):
                    auditforward.deliver_next()
        self.assertEqual(created[0].requested[3]["Authorization"], "Bearer s3cret-token")
        forward.refresh_from_db()
        self.assertEqual(forward.status, "sent")

    def test_invalid_credentials_file_is_retried_not_sent(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "real.json"
            target.write_text(json.dumps({"token": "x"}))
            (Path(folder) / "sink.json").symlink_to(target)
            with override_settings(AUDIT_CREDENTIALS_DIR=folder):
                forward = enqueue()
                connection_class, created = fake_connection(200)
                with patch("inventory.auditforward.http.client.HTTPSConnection", connection_class):
                    auditforward.deliver_next()
        self.assertEqual(created, [])
        forward.refresh_from_db()
        self.assertEqual(forward.last_error_code, "sink_credentials_invalid")

    def test_non_https_url_is_retried_without_connecting(self):
        with override_settings(AUDIT_SINK_URL="http://logs.example.internal/audit"):
            forward = enqueue()
            connection_class, created = fake_connection(200)
            with patch("inventory.auditforward.http.client.HTTPSConnection", connection_class):
                auditforward.deliver_next()
        self.assertEqual(created, [])
        forward.refresh_from_db()
        self.assertEqual((forward.status, forward.last_error_code), ("pending", "sink_url_invalid"))

    def test_server_error_retries_and_client_rejection_fails_permanently(self):
        forward = enqueue()
        now = timezone.now()
        connection_class, _ = fake_connection(status=503)
        with patch("inventory.auditforward.http.client.HTTPSConnection", connection_class):
            auditforward.deliver_next(now)
        forward.refresh_from_db()
        self.assertEqual((forward.status, forward.last_error_code), ("pending", "sink_unreachable"))
        # Past the retry backoff so the same row, not a later audit row, is claimed again.
        connection_class, _ = fake_connection(status=400)
        with patch("inventory.auditforward.http.client.HTTPSConnection", connection_class):
            auditforward.deliver_next(now + timedelta(minutes=5))
        forward.refresh_from_db()
        self.assertEqual((forward.status, forward.last_error_code), ("failed", "sink_rejected"))

    def test_tls_failure_is_distinguished_from_a_generic_transport_error(self):
        forward = enqueue()
        connection_class, _ = fake_connection(error=ssl.SSLError("certificate verify failed"))
        with patch("inventory.auditforward.http.client.HTTPSConnection", connection_class):
            auditforward.deliver_next()
        forward.refresh_from_db()
        self.assertEqual(forward.last_error_code, "sink_tls_failed")
        connection_class, _ = fake_connection(error=ConnectionRefused())
        with patch("inventory.auditforward.http.client.HTTPSConnection", connection_class):
            auditforward.deliver_next(timezone.now() + timedelta(minutes=5))
        forward.refresh_from_db()
        self.assertEqual((forward.status, forward.last_error_code), ("pending", "sink_unreachable"))

    def test_missing_url_is_retried_with_a_stable_code(self):
        with override_settings(AUDIT_SINK_URL=""):
            forward = enqueue()
            auditforward.deliver_next()
        forward.refresh_from_db()
        self.assertEqual(
            (forward.status, forward.last_error_code), ("pending", "sink_unconfigured")
        )

    def test_deliver_pending_is_bounded(self):
        for _ in range(5):
            enqueue()
        connection_class, _ = fake_connection(200)
        with patch("inventory.auditforward.http.client.HTTPSConnection", connection_class):
            self.assertEqual(auditforward.deliver_pending(limit=3), 3)
            self.assertEqual(AuditForward.objects.filter(status="sent").count(), 3)
            self.assertEqual(auditforward.deliver_pending(limit=3), 2)

    def test_no_sink_configured_means_no_delivery_attempts(self):
        forward = enqueue()
        connection_class, created = fake_connection(200)
        with override_settings(AUDIT_SINK="none"):
            with patch("inventory.auditforward.http.client.HTTPSConnection", connection_class):
                self.assertEqual(auditforward.deliver_pending(), 0)
        self.assertEqual(created, [])
        forward.refresh_from_db()
        self.assertEqual((forward.status, forward.attempts), ("pending", 0))

    def test_queue_stats_reports_backlog_age(self):
        forward = enqueue()
        AuditForward.objects.filter(pk=forward.pk).update(
            created_at=timezone.now() - timedelta(minutes=7)
        )
        stats = auditforward.queue_stats()
        self.assertEqual(stats["pending"], 1)
        self.assertEqual(stats["failed"], 0)
        self.assertGreaterEqual(stats["oldest_pending_seconds"], 400)
        self.assertIsNone(stats["last_delivered_at"])


class CredentialFileTests(SimpleTestCase):
    def test_oversized_and_malformed_files_are_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sink.json"
            with override_settings(AUDIT_CREDENTIALS_DIR=folder):
                self.assertEqual(auditforward.read_credentials(), (None, None))
                path.write_text("x" * 5000)
                self.assertEqual(
                    auditforward.read_credentials(), (None, "sink_credentials_invalid")
                )
                path.write_text(json.dumps({"token": "ok", "extra": "no"}))
                self.assertEqual(
                    auditforward.read_credentials(), (None, "sink_credentials_invalid")
                )
                path.write_text(json.dumps({"token": "bad token"}))
                self.assertEqual(
                    auditforward.read_credentials(), (None, "sink_credentials_invalid")
                )
                path.write_text(json.dumps({"token": "fine"}))
                self.assertEqual(auditforward.read_credentials(), ("fine", None))
