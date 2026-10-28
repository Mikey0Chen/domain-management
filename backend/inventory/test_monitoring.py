"""Operational alert conditions, lifecycle and the ops status endpoint."""

import json
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from accounts.test_helpers import create_test_user, verified_session
from cloudsync.models import CloudAccount, SyncRun
from django.test import TestCase, override_settings
from django.utils import timezone
from reminders.models import NotificationTask, ReminderScan

from inventory import monitoring
from inventory.models import AlertState, AuditEvent, AuditForward, Project, ServiceHeartbeat

ALERT_SETTINGS = {
    "ALERT_RECIPIENTS": ["ops-oncall@example.internal"],
    "ALERT_SILENCE_MINUTES": 60,
    "ENABLE_NOTIFICATIONS": False,
    "AUDIT_SINK": "none",
    "BACKUP_STATE_FILE": "",
    "ENABLE_CLOUD_SYNC": False,
}


def backup_state(**overrides):
    data = {
        "status": "success",
        "finished_at": timezone.now().isoformat(),
        "file": "domain_management-20261015T000000Z.dump",
        "bytes": 1024,
        "sha256": "a" * 64,
        "encrypted": False,
        "verified": True,
    }
    data.update(overrides)
    return data


@override_settings(**ALERT_SETTINGS)
class BackupConditionTests(TestCase):
    def with_state(self, content):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "last_backup.json"
        if content is not None:
            path.write_text(content if isinstance(content, str) else json.dumps(content))
        with override_settings(BACKUP_STATE_FILE=str(path)):
            return monitoring.backup_condition(timezone.now())

    def test_unconfigured_and_healthy_states_do_not_alert(self):
        self.assertIsNone(monitoring.backup_condition(timezone.now()))
        self.assertIsNone(self.with_state(backup_state()))

    def test_stale_failed_and_unreadable_states_alert(self):
        old = (timezone.now() - timedelta(hours=27)).isoformat()
        self.assertEqual(self.with_state(backup_state(finished_at=old))["reason"], "stale")
        self.assertEqual(
            self.with_state(backup_state(status="failed", error="pg_dump exit 1"))["reason"],
            "last_run_failed",
        )
        self.assertEqual(self.with_state("not json")["reason"], "state_unreadable")
        self.assertEqual(self.with_state(None)["reason"], "state_unreadable")

    def test_backup_status_reports_freshness_for_the_ops_page(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "last_backup.json"
            path.write_text(json.dumps(backup_state()))
            with override_settings(BACKUP_STATE_FILE=str(path)):
                status = monitoring.backup_status(timezone.now())
        self.assertTrue(status["configured"])
        self.assertTrue(status["healthy"])
        self.assertLess(status["age_seconds"], 60)
        self.assertFalse(status["encrypted"])


@override_settings(**ALERT_SETTINGS)
class SyncConditionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name="监控项目")
        cls.account = CloudAccount.objects.create(
            slug="monitored", name="监控连接", default_project=cls.project, enabled=True
        )

    def record_run(self, status):
        return SyncRun.objects.create(account=self.account, status=status)

    def test_disabled_sync_never_alerts(self):
        with override_settings(ENABLE_CLOUD_SYNC=False):
            self.record_run("failed")
            self.record_run("failed")
            self.assertIsNone(monitoring.sync_condition(timezone.now()))

    @override_settings(ENABLE_CLOUD_SYNC=True)
    def test_two_consecutive_failures_alert_and_a_single_one_does_not(self):
        self.record_run("failed")
        self.assertIsNone(monitoring.sync_condition(timezone.now()))
        self.record_run("failed")
        detail = monitoring.sync_condition(timezone.now())
        self.assertEqual(
            detail, {"accounts": [{"account": "monitored", "reason": "two_consecutive_failures"}]}
        )

    @override_settings(ENABLE_CLOUD_SYNC=True)
    def test_stale_success_alert_and_fresh_success_does_not(self):
        self.record_run("success")
        self.account.last_success_at = timezone.now() - timedelta(hours=27)
        self.account.save(update_fields=["last_success_at"])
        detail = monitoring.sync_condition(timezone.now())
        self.assertEqual(detail["accounts"][0]["reason"], "stale_success")
        self.account.last_success_at = timezone.now() - timedelta(hours=1)
        self.account.save(update_fields=["last_success_at"])
        self.assertIsNone(monitoring.sync_condition(timezone.now()))

    @override_settings(ENABLE_CLOUD_SYNC=True)
    def test_never_succeeded_alerts_only_after_the_window(self):
        CloudAccount.objects.filter(pk=self.account.pk).update(
            created_at=timezone.now() - timedelta(hours=27)
        )
        self.account.refresh_from_db()
        self.record_run("failed")
        self.assertEqual(
            monitoring.sync_condition(timezone.now())["accounts"][0]["reason"],
            "no_success_since_creation",
        )

    @override_settings(ENABLE_CLOUD_SYNC=True)
    def test_disabled_accounts_are_ignored(self):
        self.account.enabled = False
        self.account.save(update_fields=["enabled"])
        self.record_run("failed")
        self.record_run("failed")
        self.assertIsNone(monitoring.sync_condition(timezone.now()))


@override_settings(**ALERT_SETTINGS)
class OtherConditionTests(TestCase):
    def test_notify_failures_count_only_failed_tasks(self):
        self.assertIsNone(monitoring.notify_condition(timezone.now()))
        NotificationTask.objects.create(
            kind="test", recipients=["a@example.com"], subject="s", body="b", status="queued"
        )
        self.assertIsNone(monitoring.notify_condition(timezone.now()))
        NotificationTask.objects.create(
            kind="test", recipients=["a@example.com"], subject="s", body="b", status="failed"
        )
        self.assertEqual(monitoring.notify_condition(timezone.now())["failed_tasks"], 1)

    def test_audit_backlog_needs_a_sink_and_tracks_lag_and_failures(self):
        from inventory.models import AuditEvent as Event

        event = Event.objects.create(actor="t", action="x", object_type="t")
        forward = AuditForward.objects.create(event=event, sink="syslog")
        self.assertIsNone(monitoring.audit_condition(timezone.now()))
        with override_settings(AUDIT_SINK="syslog"):
            AuditForward.objects.filter(pk=forward.pk).update(
                created_at=timezone.now() - timedelta(minutes=6)
            )
            detail = monitoring.audit_condition(timezone.now())
            self.assertGreaterEqual(detail["oldest_pending_seconds"], 300)
            AuditForward.objects.filter(pk=forward.pk).update(status="failed")
            detail = monitoring.audit_condition(timezone.now())
            self.assertEqual(detail["failed"], 1)
            AuditForward.objects.filter(pk=forward.pk).update(status="sent")
            self.assertIsNone(monitoring.audit_condition(timezone.now()))

    def test_scan_staleness(self):
        self.assertIsNone(monitoring.scan_condition(timezone.now()))
        scan = ReminderScan.objects.create(scan_date=timezone.localdate(), status="failed")
        self.assertEqual(monitoring.scan_condition(timezone.now())["last_success_at"], None)
        ReminderScan.objects.filter(pk=scan.pk).update(
            status="success", finished_at=timezone.now() - timedelta(hours=31)
        )
        detail = monitoring.scan_condition(timezone.now())
        self.assertIsNotNone(detail["last_success_at"])
        ReminderScan.objects.filter(pk=scan.pk).update(finished_at=timezone.now())
        self.assertIsNone(monitoring.scan_condition(timezone.now()))


@override_settings(**ALERT_SETTINGS)
class AlertLifecycleTests(TestCase):
    def failed_task(self):
        return NotificationTask.objects.create(
            kind="test", recipients=["a@example.com"], subject="s", body="b", status="failed"
        )

    def smtp_config(self):
        return {
            "host": "smtp.example.com",
            "port": 465,
            "username": "robot",
            "password": "s3cret-value",
            "sender": "robot@example.com",
            "security": "ssl",
        }

    def test_condition_opens_attempts_once_and_records_the_failure(self):
        self.failed_task()
        now = timezone.now()
        self.assertEqual(monitoring.run_checks(now), ["notify_failures"])
        state = AlertState.objects.get(key="notify_failures")
        self.assertTrue(state.active)
        self.assertEqual(state.last_error_code, "channel_disabled")
        self.assertTrue(AuditEvent.objects.filter(action="alert.opened").exists())
        self.assertTrue(AuditEvent.objects.filter(action="alert.notify_failed").exists())
        # Inside the silence window no second attempt happens.
        monitoring.run_checks(now + timedelta(minutes=30))
        state.refresh_from_db()
        self.assertEqual(state.last_attempt_at, now)
        self.assertEqual(AuditEvent.objects.filter(action="alert.notify_failed").count(), 1)
        # After the window the alert is repeated.
        monitoring.run_checks(now + timedelta(minutes=61))
        state.refresh_from_db()
        self.assertEqual(state.last_attempt_at, now + timedelta(minutes=61))
        self.assertEqual(AuditEvent.objects.filter(action="alert.notify_failed").count(), 2)

    def test_successful_delivery_and_resolution_notice(self):
        task = self.failed_task()
        server = Mock()
        server.send_message.return_value = {}
        with (
            override_settings(ENABLE_NOTIFICATIONS=True),
            patch("reminders.channel.read_smtp", return_value=self.smtp_config()),
            patch("reminders.channel.smtplib.SMTP_SSL", return_value=server),
        ):
            monitoring.run_checks()
        state = AlertState.objects.get(key="notify_failures")
        self.assertIsNotNone(state.last_sent_at)
        self.assertEqual(state.last_error_code, "")
        message = server.send_message.call_args.args[0]
        self.assertIn("告警", message["Subject"])
        self.assertEqual(message["To"], "ops-oncall@example.internal")
        self.assertIn("notify_failures", message.get_content())
        self.assertTrue(AuditEvent.objects.filter(action="alert.notified").exists())
        # Recovery: the condition clears, a resolution notice is sent once and the state closes.
        task.status = "sent"
        task.save(update_fields=["status"])
        server2 = Mock()
        server2.send_message.return_value = {}
        with (
            override_settings(ENABLE_NOTIFICATIONS=True),
            patch("reminders.channel.read_smtp", return_value=self.smtp_config()),
            patch("reminders.channel.smtplib.SMTP_SSL", return_value=server2),
        ):
            self.assertEqual(monitoring.run_checks(), [])
        state.refresh_from_db()
        self.assertFalse(state.active)
        self.assertTrue(AuditEvent.objects.filter(action="alert.resolved").exists())
        self.assertIn("恢复", server2.send_message.call_args.args[0]["Subject"])
        with (
            override_settings(ENABLE_NOTIFICATIONS=True),
            patch("reminders.channel.read_smtp", return_value=self.smtp_config()),
            patch("reminders.channel.smtplib.SMTP_SSL", return_value=server2),
        ):
            monitoring.run_checks()
        self.assertEqual(server2.send_message.call_count, 1)

    def test_missing_recipients_are_recorded_without_sending(self):
        self.failed_task()
        with override_settings(ALERT_RECIPIENTS=[]):
            monitoring.run_checks()
        self.assertTrue(
            AuditEvent.objects.filter(
                action="alert.notify_failed", changes__error_code="alert_recipients_unset"
            ).exists()
        )
        state = AlertState.objects.get(key="notify_failures")
        # The attempt is recorded (so the silence window applies) but nothing was sent.
        self.assertIsNotNone(state.last_attempt_at)
        self.assertIsNone(state.last_sent_at)
        self.assertTrue(state.active)

    def test_repeat_delivery_is_silenced_per_key(self):
        self.failed_task()
        server = Mock()
        server.send_message.return_value = {}
        now = timezone.now()
        with (
            override_settings(ENABLE_NOTIFICATIONS=True),
            patch("reminders.channel.read_smtp", return_value=self.smtp_config()),
            patch("reminders.channel.smtplib.SMTP_SSL", return_value=server),
        ):
            monitoring.run_checks(now)
            monitoring.run_checks(now + timedelta(minutes=10))
            self.assertEqual(server.send_message.call_count, 1)
            monitoring.run_checks(now + timedelta(minutes=61))
            self.assertEqual(server.send_message.call_count, 2)


@override_settings(**ALERT_SETTINGS, RELEASE_VERSION="1.0.0-rc.1", RELEASE_COMMIT="deadbeef")
class OpsStatusTests(TestCase):
    def test_cloud_operators_see_status_others_do_not(self):
        operator, _, _ = create_test_user("ops-admin", "domain_admin", True)
        owner, _, _ = create_test_user("ops-owner", "owner", False)
        ServiceHeartbeat.objects.update_or_create(
            name="worker", defaults={"last_seen": timezone.now()}
        )
        verified_session(self.client, owner)
        self.assertEqual(self.client.get("/api/v1/ops/status").status_code, 403)
        verified_session(self.client, operator)
        response = self.client.get("/api/v1/ops/status")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["release"], {"version": "1.0.0-rc.1", "commit": "deadbeef"})
        self.assertTrue(data["worker"]["available"])
        self.assertFalse(data["backup"]["configured"])
        self.assertEqual(data["audit"]["sink"], "none")
        self.assertEqual(data["alerts"], [])
        self.assertEqual(data["notify"]["failed"], 0)
        self.assertFalse(data["sync"]["enabled"])
        self.assertTrue(AuditEvent.objects.filter(action="ops.status.read").exists())
