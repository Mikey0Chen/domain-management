import json
import secrets
import smtplib
import ssl
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
from pathlib import Path
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from accounts.models import ProjectGrant
from accounts.test_helpers import create_test_user, verified_session
from cloudsync.models import CloudAccount, DomainAsset
from cloudsync.service import run_next
from cloudsync.tests import raw, response, source
from django.db import DatabaseError, close_old_connections, connections
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from inventory.models import AuditEvent, Project

from . import channel, service
from .models import (
    NOTIFIABLE_KINDS,
    ChannelStatus,
    ExpiryReminder,
    NotificationTask,
    ReminderEvent,
    ReminderRule,
    ReminderScan,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")
MONDAY = date(2026, 10, 12)
RULE_KEYS = [
    "levels",
    "digest_within_days",
    "escalation_workdays",
    "scan_time",
    "include_domain_names",
    "login_url",
    "admin_recipients",
]


def at(day, hour=10):
    """A timezone-aware instant at the given hour on a Beijing calendar date."""
    return datetime.combine(day, time(hour), tzinfo=SHANGHAI)


class ReminderData(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name="提醒项目")
        cls.other = Project.objects.create(name="隔离项目")
        cls.admin, _, _ = create_test_user("reminder-admin", "domain_admin", True)
        cls.owner, _, _ = create_test_user("reminder-owner", "owner", False)
        cls.owner.email = "owner@example.com"
        cls.owner.save(update_fields=["email"])
        cls.approver, _, _ = create_test_user("reminder-approver", "approver", False)
        for user in (cls.owner, cls.approver):
            ProjectGrant.objects.create(user=user, project=cls.project)
        cls.account = CloudAccount.objects.create(
            slug="reminders", name="提醒测试连接", default_project=cls.project, enabled=True
        )
        rule = ReminderRule.current()
        rule.admin_recipients = ["admins@example.com"]
        rule.login_url = "https://domain.example.com:8088"
        rule.save()

    def asset(self, name, days, owner=None, base=None, project=None, **extra):
        base = base or timezone.localdate()
        extra.setdefault("last_seen_at", timezone.now())
        return DomainAsset.objects.create(
            account=self.account,
            name=name,
            project_scope=project or self.project,
            expires_on=base + timedelta(days=days),
            responsible_user=owner,
            owner=owner.username if owner else "",
            **extra,
        )

    def scan(self, now=None, requested_by="test"):
        return ReminderScan.objects.get(pk=service.run_scan_now(requested_by, now))

    def reminder(self, asset):
        return ExpiryReminder.objects.get(asset=asset, status__in=["open", "acknowledged"])


@override_settings(ENABLE_NOTIFICATIONS=True)
class ScanTests(ReminderData):
    def test_levels_backfill_audience_and_tasks(self):
        thirty = self.asset("thirty.example", 30, self.owner)
        five = self.asset("five.example", 5)
        past = self.asset("past.example", -3)
        self.asset("far.example", 90)
        scan = self.scan()
        self.assertEqual(scan.status, "success")
        self.assertEqual(ExpiryReminder.objects.count(), 3)
        level = ReminderEvent.objects.get(reminder__asset=thirty, kind="level")
        self.assertEqual((level.level_days, level.backfilled, level.audience), (30, False, "owner"))
        level = ReminderEvent.objects.get(reminder__asset=five, kind="level")
        self.assertEqual((level.level_days, level.backfilled, level.audience), (7, True, "admins"))
        self.assertTrue(ReminderEvent.objects.filter(reminder__asset=five, kind="digest").exists())
        self.assertEqual(self.reminder(past).current_level_days, 0)
        owner_task = NotificationTask.objects.get(kind="owner")
        self.assertEqual(
            (owner_task.recipients, owner_task.status), (["owner@example.com"], "queued")
        )
        self.assertIn("你有 1 个域名需要处理", owner_task.subject)
        self.assertNotIn("thirty.example", owner_task.body)
        admins_task = NotificationTask.objects.get(kind="admins")
        self.assertEqual(admins_task.recipients, ["admins@example.com"])
        self.assertEqual(admins_task.events.filter(reminder__asset=five).count(), 2)
        self.assertFalse(
            ReminderEvent.objects.filter(kind__in=NOTIFIABLE_KINDS, task__isnull=True).exists()
        )
        self.assertEqual(scan.stats, {"assets": 3, "events": 5, "closed": 0, "tasks": 2})

    def test_repeated_scan_creates_no_duplicates(self):
        self.asset("thirty.example", 30, self.owner)
        first = self.scan()
        second = self.scan()
        self.assertEqual(ReminderEvent.objects.filter(kind="level").count(), 1)
        self.assertEqual(NotificationTask.objects.count(), 1)
        self.assertEqual((first.stats["tasks"], second.stats["tasks"]), (1, 0))

    def test_next_day_digest_carries_only_new_events(self):
        self.asset("week.example", 7, self.owner, base=MONDAY)
        self.scan(at(MONDAY))
        self.scan(at(MONDAY + timedelta(days=1)))
        digests = ReminderEvent.objects.filter(kind="digest").order_by("scan_date")
        self.assertEqual([item.scan_date for item in digests], [MONDAY, MONDAY + timedelta(days=1)])
        tasks = NotificationTask.objects.order_by("created_at")
        self.assertEqual([task.events.count() for task in tasks], [2, 1])
        self.assertEqual(ReminderEvent.objects.filter(kind="level").count(), 1)

    def test_cycle_rollover_closes_old_reminder_via_sync_hook_and_scan(self):
        alpha = self.asset("alpha.example", 10, self.owner)
        self.scan()
        old = self.reminder(alpha)
        with override_settings(ENABLE_CLOUD_SYNC=True):
            self.assertTrue(run_next(lambda slug: source(response([raw()]))))
        old.refresh_from_db()
        self.assertEqual((old.status, old.close_reason), ("closed", "cycle_rolled"))
        self.assertTrue(
            AuditEvent.objects.filter(action="reminder.closed", actor="sync_worker").exists()
        )
        alpha.refresh_from_db()
        self.assertEqual(str(alpha.expires_on), "2030-01-01")
        self.scan()
        self.assertEqual(ExpiryReminder.objects.filter(asset=alpha).count(), 1)
        beta = self.asset("beta.example", 10)
        self.scan()
        DomainAsset.objects.filter(pk=beta.pk).update(
            expires_on=timezone.localdate() + timedelta(days=20)
        )
        self.scan()
        reminders = ExpiryReminder.objects.filter(asset=beta).order_by("cycle_expires_on")
        self.assertEqual([item.status for item in reminders], ["closed", "open"])
        self.assertEqual(reminders[0].close_reason, "cycle_rolled")
        DomainAsset.objects.filter(pk=beta.pk).update(expires_on=None)
        self.scan()
        self.assertEqual(
            ExpiryReminder.objects.filter(asset=beta, close_reason="expiry_unknown").count(), 1
        )

    def test_escalation_counts_workdays_and_skips_weekends(self):
        thirty = self.asset("thirty.example", 30, self.owner, base=MONDAY)
        self.scan(at(MONDAY))
        self.scan(at(MONDAY + timedelta(days=1)))
        self.assertIsNone(self.reminder(thirty).escalated_at)
        self.scan(at(MONDAY + timedelta(days=2)))
        self.assertIsNotNone(self.reminder(thirty).escalated_at)
        escalated = ReminderEvent.objects.get(kind="escalated")
        self.assertEqual(escalated.audience, "admins")
        self.assertIn(escalated, NotificationTask.objects.get(kind="admins").events.all())
        friday = MONDAY + timedelta(days=4)
        weekend = self.asset("weekend.example", 30, self.owner, base=friday)
        self.scan(at(friday))
        self.scan(at(friday + timedelta(days=3)))
        self.assertIsNone(self.reminder(weekend).escalated_at)
        self.scan(at(friday + timedelta(days=4)))
        self.assertIsNotNone(self.reminder(weekend).escalated_at)
        self.assertEqual(service.workdays_between(friday, friday + timedelta(days=4)), 2)

    def test_acknowledged_reminder_reopens_on_new_level(self):
        thirty = self.asset("thirty.example", 31, self.owner, base=MONDAY)
        self.scan(at(MONDAY))
        reminder = self.reminder(thirty)
        self.assertEqual(reminder.current_level_days, 60)
        ExpiryReminder.objects.filter(pk=reminder.pk).update(
            status="acknowledged", acknowledged_by="owner"
        )
        later = MONDAY + timedelta(days=5)
        self.scan(at(later))
        reminder.refresh_from_db()
        self.assertEqual((reminder.status, reminder.current_level_days), ("open", 30))
        self.assertTrue(ReminderEvent.objects.filter(reminder=reminder, kind="reopened").exists())
        self.assertEqual(timezone.localtime(reminder.opened_at).date(), later)

    def test_owner_without_email_and_missing_recipients(self):
        nomail, _, _ = create_test_user("reminder-nomail", "owner", False)
        ProjectGrant.objects.create(user=nomail, project=self.project)
        self.asset("nomail.example", 20, nomail)
        rule = ReminderRule.current()
        rule.admin_recipients = []
        rule.save()
        first = self.scan()
        self.assertEqual(first.stats["tasks"], 0)
        event = ReminderEvent.objects.get(kind="level")
        self.assertEqual((event.audience, event.task), ("admins", None))
        rule.admin_recipients = ["ops@example.com"]
        rule.save()
        second = self.scan()
        self.assertEqual(second.stats["tasks"], 1)
        event.refresh_from_db()
        self.assertEqual(event.task.recipients, ["ops@example.com"])

    @override_settings(ENABLE_NOTIFICATIONS=False)
    def test_suppressed_when_notifications_disabled(self):
        self.asset("thirty.example", 30, self.owner)
        self.scan()
        task = NotificationTask.objects.get()
        self.assertEqual((task.status, task.events.count()), ("suppressed", 1))
        self.assertTrue(AuditEvent.objects.filter(action="notify.suppressed").exists())

    def test_render_flags_stale_and_missing_and_lists_names_only_when_enabled(self):
        stale = self.asset(
            "stale.example", 5, self.owner, last_seen_at=timezone.now() - timedelta(days=2)
        )
        self.asset("missing.example", 5, self.owner, missing_since=timezone.now())
        self.scan()
        body = NotificationTask.objects.get(kind="owner").body
        self.assertIn("超过 24 小时未刷新", body)
        self.assertIn("未见", body)
        self.assertNotIn("stale.example", body)
        self.assertIn("https://domain.example.com:8088", body)
        rule = ReminderRule.current()
        rule.include_domain_names = True
        rule.save()
        self.scan(at(timezone.localdate() + timedelta(days=1)))
        body = NotificationTask.objects.order_by("created_at").last().body
        self.assertIn(f"- {stale.name}", body)

    def test_scheduled_scan_runs_on_first_start_then_after_scan_time(self):
        self.asset("thirty.example", 30, self.owner)
        self.assertTrue(service.scan_if_due(at(MONDAY, 8)))
        self.assertEqual(ReminderScan.objects.filter(status="success").count(), 1)
        self.assertFalse(service.scan_if_due(at(MONDAY, 8)))
        self.assertFalse(service.scan_if_due(at(MONDAY + timedelta(days=1), 8)))
        self.assertTrue(service.scan_if_due(at(MONDAY + timedelta(days=1), 9)))
        self.assertFalse(service.scan_if_due(at(MONDAY + timedelta(days=1), 9)))
        self.assertEqual(ReminderScan.objects.filter(status="success").count(), 2)

    def test_queued_scan_is_claimed_and_stale_lease_is_fenced(self):
        ReminderScan.objects.create(scan_date=MONDAY, requested_by="admin")
        self.assertTrue(service.scan_if_due(at(MONDAY, 8)))
        self.assertEqual(ReminderScan.objects.get(requested_by="admin").status, "success")
        stale = ReminderScan.objects.create(
            scan_date=MONDAY + timedelta(days=1), status="running", lease_until=at(MONDAY, 8)
        )
        self.assertIsNone(service.claim_scan(at(MONDAY, 9)))
        stale.refresh_from_db()
        self.assertEqual((stale.status, stale.error_code), ("failed", "worker_interrupted"))


class ParallelClaimTests(TransactionTestCase):
    def test_parallel_workers_only_claim_one_scan(self):
        ReminderScan.objects.create(scan_date=MONDAY)

        def take(_):
            close_old_connections()
            try:
                result = service.claim_scan(at(MONDAY, 9))
                return result.pk if result else None
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(take, range(2)))
        self.assertEqual(sum(1 for item in results if item), 1)


@override_settings(ENABLE_NOTIFICATIONS=True)
class DeliveryTests(ReminderData):
    def task(self, status="queued", **extra):
        return NotificationTask.objects.create(
            kind="admins",
            recipients=["admins@example.com"],
            subject="测试",
            body="正文",
            status=status,
            **extra,
        )

    def config(self, security="ssl"):
        return {
            "host": "smtp.example.com",
            "port": 465,
            "username": "robot",
            "password": "s3cret-value",
            "sender": "robot@example.com",
            "security": security,
        }

    def test_successful_delivery_records_status_and_audit(self):
        task = self.task()
        server = Mock()
        server.send_message.return_value = {}
        with (
            patch("reminders.channel.read_smtp", return_value=self.config()),
            patch("reminders.channel.smtplib.SMTP_SSL", return_value=server) as smtp,
        ):
            self.assertTrue(service.deliver_next())
        task.refresh_from_db()
        self.assertEqual(task.status, "sent")
        self.assertIsNotNone(task.sent_at)
        self.assertEqual(smtp.call_args.kwargs["timeout"], 10)
        self.assertIsInstance(smtp.call_args.kwargs["context"], ssl.SSLContext)
        server.login.assert_called_once_with("robot", "s3cret-value")
        self.assertEqual(server.send_message.call_args.args[0]["To"], "admins@example.com")
        status = ChannelStatus.objects.get(name="smtp")
        self.assertEqual(status.consecutive_failures, 0)
        self.assertIsNotNone(status.last_success_at)
        event = AuditEvent.objects.get(action="notify.sent")
        self.assertEqual(event.changes["recipients"], 1)
        self.assertNotIn("admins@example.com", json.dumps(event.changes))

    def test_starttls_path_verifies_certificates(self):
        self.task()
        server = Mock()
        server.send_message.return_value = {}
        with (
            patch("reminders.channel.read_smtp", return_value=self.config("starttls")),
            patch("reminders.channel.smtplib.SMTP", return_value=server),
        ):
            service.deliver_next()
        self.assertIsInstance(server.starttls.call_args.kwargs["context"], ssl.SSLContext)
        self.assertEqual(NotificationTask.objects.get().status, "sent")

    def test_errors_map_to_codes_without_secrets_and_back_off(self):
        cases = [
            (smtplib.SMTPAuthenticationError(535, b"bad s3cret-value"), "channel_auth_failed"),
            (smtplib.SMTPRecipientsRefused({"a@example.com": (550, b"no")}), "channel_rejected"),
            (ssl.SSLError("certificate verify failed"), "channel_tls_failed"),
            (OSError("timed out"), "channel_unreachable"),
            (smtplib.SMTPNotSupportedError("STARTTLS"), "channel_tls_failed"),
        ]
        task = self.task()
        for index, (error, code) in enumerate(cases, start=1):
            with (
                patch("reminders.channel.read_smtp", return_value=self.config()),
                patch("reminders.channel.smtplib.SMTP_SSL", side_effect=error),
            ):
                service.deliver_next(timezone.now() + timedelta(days=index))
            task.refresh_from_db()
            self.assertEqual((task.attempts, task.last_error_code), (index, code))
            self.assertEqual(task.status, "failed" if index == 5 else "queued")
        self.assertTrue(AuditEvent.objects.filter(action="notify.failed").exists())
        for event in AuditEvent.objects.all():
            self.assertNotIn("s3cret-value", json.dumps(event.changes, ensure_ascii=False))
        self.assertEqual(ChannelStatus.objects.get(name="smtp").consecutive_failures, 5)

    def test_sending_lease_takeover_marks_failed(self):
        task = self.task(status="sending", lease_until=timezone.now() - timedelta(minutes=1))
        self.assertTrue(service.deliver_next())
        task.refresh_from_db()
        self.assertEqual((task.status, task.last_error_code), ("failed", "worker_interrupted"))

    @override_settings(ENABLE_NOTIFICATIONS=False)
    def test_disabled_flag_blocks_outbound_delivery(self):
        task = self.task()
        with patch("reminders.channel.smtplib.SMTP_SSL") as smtp:
            service.deliver_next()
        smtp.assert_not_called()
        task.refresh_from_db()
        self.assertEqual(task.last_error_code, "channel_disabled")


class ChannelFileTests(SimpleTestCase):
    def test_credential_file_validation_and_symlink_rejection(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            override_settings(NOTIFY_CREDENTIALS_DIR=folder),
        ):
            self.assertFalse(channel.channel_configured())
            with self.assertRaises(channel.ChannelError) as caught:
                channel.read_smtp()
            self.assertEqual(caught.exception.code, "channel_unconfigured")
            target = Path(folder) / "smtp.json"
            secret = secrets.token_urlsafe(16)
            valid = {
                "host": "smtp.example.com",
                "port": 465,
                "username": "robot",
                "password": secret,
                "sender": "robot@example.com",
                "security": "ssl",
            }
            target.write_text(json.dumps(valid))
            self.assertTrue(channel.channel_configured())
            self.assertEqual(channel.read_smtp()["password"], secret)
            for broken in [
                {**valid, "port": "465"},
                {**valid, "port": 70000},
                {**valid, "security": "none"},
                {**valid, "host": "smtp.example.com "},
                {**valid, "sender": "robot"},
                {**valid, "extra": "x"},
                {key: value for key, value in valid.items() if key != "password"},
            ]:
                target.write_text(json.dumps(broken))
                with (
                    self.subTest(keys=sorted(broken)),
                    self.assertRaises(channel.ChannelError) as caught,
                ):
                    channel.read_smtp()
                self.assertEqual(caught.exception.code, "channel_invalid")
                self.assertNotIn(secret, str(caught.exception))
            target.unlink()
            (Path(folder) / "real.json").write_text(json.dumps(valid))
            target.symlink_to(Path(folder) / "real.json")
            self.assertFalse(channel.channel_configured())
            with self.assertRaises(channel.ChannelError):
                channel.read_smtp()


class ApiTests(ReminderData):
    def setUp(self):
        self.visible = self.asset("visible.example", 10, self.owner)
        self.hidden = self.asset("hidden.example", 10, project=self.other)
        service.run_scan_now("test")
        ReminderScan.objects.update(created_at=timezone.now() - timedelta(minutes=5))
        verified_session(self.client, self.owner)

    def post(self, url, data):
        return self.client.post(url, data, content_type="application/json")

    def test_list_is_project_scoped_and_detail_hides_other_projects(self):
        data = self.client.get("/api/v1/reminders").json()
        self.assertEqual([item["domain"] for item in data["results"]], ["visible.example"])
        self.assertEqual(data["overview"]["open"], 1)
        self.assertEqual(data["results"][0]["level_days"], 30)
        hidden = ExpiryReminder.objects.get(asset=self.hidden)
        self.assertEqual(self.client.get(f"/api/v1/reminders/{hidden.pk}").status_code, 404)
        verified_session(self.client, self.approver)
        self.assertEqual(self.client.get("/api/v1/reminders").status_code, 200)
        verified_session(self.client, self.admin)
        self.assertEqual(self.client.get("/api/v1/reminders").json()["count"], 2)

    def test_acknowledge_flow_version_conflict_and_role_checks(self):
        item = ExpiryReminder.objects.get(asset=self.visible)
        url = f"/api/v1/reminders/{item.pk}"
        result = self.post(url, {"action": "acknowledge", "version": 1, "note": "已知悉，本周处理"})
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(result.json()["result"]["status"], "acknowledged")
        self.assertEqual(
            self.post(url, {"action": "acknowledge", "version": 1, "note": "重复"}).status_code, 409
        )
        rejected = self.post(url, {"action": "acknowledge", "version": 2, "note": "x", "extra": 1})
        self.assertEqual(rejected.status_code, 400)
        self.assertTrue(AuditEvent.objects.filter(action="reminder.acknowledged").exists())
        self.assertTrue(ReminderEvent.objects.filter(reminder=item, kind="acknowledged").exists())
        verified_session(self.client, self.approver)
        self.assertEqual(
            self.post(url, {"action": "acknowledge", "version": 2, "note": "审批人"}).status_code,
            403,
        )

    def test_audit_failure_rolls_back_acknowledgement(self):
        item = ExpiryReminder.objects.get(asset=self.visible)
        with patch("reminders.views.record", side_effect=DatabaseError("audit")):
            response = self.post(
                f"/api/v1/reminders/{item.pk}",
                {"action": "acknowledge", "version": 1, "note": "x"},
            )
        # DRF converts the unhandled error into a generic 500; the write must have rolled back.
        self.assertEqual(response.status_code, 500)
        self.assertNotIn("audit", response.content.decode())
        item.refresh_from_db()
        self.assertEqual(item.status, "open")
        self.assertFalse(ReminderEvent.objects.filter(reminder=item, kind="acknowledged").exists())

    def test_rules_permissions_validation_and_versioning(self):
        self.assertEqual(self.client.get("/api/v1/notify/rules").status_code, 403)
        verified_session(self.client, self.admin)
        rule = self.client.get("/api/v1/notify/rules").json()["result"]
        self.assertEqual(rule["levels"], [60, 30, 7, 1])
        payload = {**{key: rule[key] for key in RULE_KEYS}, "version": rule["version"]}

        def patch_rules(**changes):
            return self.client.patch(
                "/api/v1/notify/rules", {**payload, **changes}, content_type="application/json"
            )

        self.assertEqual(patch_rules(levels=[30, 30]).status_code, 400)
        self.assertEqual(patch_rules(login_url="http://insecure.example").status_code, 400)
        self.assertEqual(patch_rules(login_url="https://admin@host.example").status_code, 400)
        self.assertEqual(patch_rules(admin_recipients=["not-an-email"]).status_code, 400)
        result = patch_rules(
            levels=[7, 45, 1],
            admin_recipients=["ops@example.com", "lead@example.com"],
            scan_time="08:30",
        )
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(result.json()["result"]["levels"], [45, 7, 1])
        self.assertEqual(result.json()["result"]["scan_time"], "08:30")
        self.assertEqual(result.json()["result"]["version"], 2)
        self.assertEqual(patch_rules(levels=[60]).status_code, 409)
        event = AuditEvent.objects.get(action="notify.rules_updated")
        self.assertEqual(event.changes["after"]["levels"], [45, 7, 1])

    def test_status_scan_test_message_and_retry(self):
        self.assertEqual(self.client.get("/api/v1/notify/status").status_code, 403)
        verified_session(self.client, self.admin)
        status = self.client.get("/api/v1/notify/status").json()
        self.assertFalse(status["channel"]["configured"])
        self.assertEqual(status["last_scan"]["status"], "success")
        self.assertEqual(status["counts"]["suppressed"], NotificationTask.objects.count())
        self.assertNotIn('"recipients"', json.dumps(status["tasks"]))
        scan = self.post("/api/v1/notify/scan", {})
        self.assertEqual(scan.status_code, 202, scan.content)
        self.assertEqual(scan.json()["result"]["status"], "queued")
        self.assertEqual(
            self.post("/api/v1/notify/scan", {}).json()["result"]["id"],
            scan.json()["result"]["id"],
        )
        ReminderScan.objects.filter(status="queued").update(status="failed")
        self.assertEqual(self.post("/api/v1/notify/scan", {}).status_code, 429)
        test = self.post("/api/v1/notify/test", {})
        self.assertEqual(test.status_code, 202, test.content)
        self.assertEqual(test.json()["result"]["status"], "suppressed")
        self.assertEqual(self.post("/api/v1/notify/test", {}).status_code, 429)
        task = NotificationTask.objects.get(kind="test")
        self.assertEqual(self.post(f"/api/v1/notify/tasks/{task.pk}/retry", {}).status_code, 409)
        NotificationTask.objects.filter(pk=task.pk).update(status="failed", attempts=5)
        retry = self.post(f"/api/v1/notify/tasks/{task.pk}/retry", {})
        self.assertEqual(retry.status_code, 200, retry.content)
        self.assertEqual(retry.json()["result"]["status"], "queued")
        self.assertTrue(AuditEvent.objects.filter(action="notify.retry_requested").exists())


class AccountEmailTests(TestCase):
    def test_security_admin_manages_reminder_email(self):
        security, _, _ = create_test_user("email-security", "security_admin", False)
        verified_session(self.client, security)
        created = self.client.post(
            "/api/v1/accounts",
            {"username": "mailuser", "role": "owner", "email": "mail@example.com"},
            content_type="application/json",
        )
        self.assertEqual(created.status_code, 201, created.content)
        self.assertEqual(created.json()["user"]["email"], "mail@example.com")
        pk = created.json()["user"]["id"]
        updated = self.client.patch(
            f"/api/v1/accounts/{pk}", {"email": "new@example.com"}, content_type="application/json"
        )
        self.assertEqual(updated.status_code, 200, updated.content)
        self.assertEqual(updated.json()["user"]["email"], "new@example.com")
        rejected = self.client.patch(
            f"/api/v1/accounts/{pk}", {"email": "bad"}, content_type="application/json"
        )
        self.assertEqual(rejected.status_code, 400)
