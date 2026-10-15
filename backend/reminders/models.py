import uuid
from datetime import time

from django.db import IntegrityError, models, transaction
from django.utils import timezone

DEFAULT_LEVELS = [60, 30, 7, 1]
REMINDER_STATUSES = [("open", "待处理"), ("acknowledged", "已知悉"), ("closed", "已关闭")]
ACTIVE_REMINDER_STATUSES = ["open", "acknowledged"]
EVENT_KINDS = [
    ("level", "到期提醒"),
    ("reopened", "重新提醒"),
    ("escalated", "升级提醒"),
    ("digest", "每日汇总"),
    ("acknowledged", "已知悉"),
    ("closed", "已关闭"),
]
NOTIFIABLE_KINDS = ["level", "escalated", "digest"]


def default_levels():
    return list(DEFAULT_LEVELS)


class ReminderRule(models.Model):
    """Single configuration row (pk=1) maintained by cloud operators."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1)
    levels = models.JSONField(default=default_levels)
    digest_within_days = models.PositiveIntegerField(default=7)
    escalation_workdays = models.PositiveIntegerField(default=2)
    scan_time = models.TimeField(default=time(9, 0))
    include_domain_names = models.BooleanField(default=False)
    login_url = models.CharField(max_length=200, blank=True)
    admin_recipients = models.JSONField(default=list)
    version = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.CharField(max_length=80, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(id=1), name="reminder_rule_singleton")
        ]

    @classmethod
    def current(cls):
        rule = cls.objects.filter(pk=1).first()
        if rule is not None:
            return rule
        try:
            with transaction.atomic():
                return cls.objects.create(pk=1)
        except IntegrityError:
            return cls.objects.get(pk=1)


class ExpiryReminder(models.Model):
    """One to-do per asset and expiry cycle; a changed cloud expiry date starts a new cycle."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    asset = models.ForeignKey(
        "cloudsync.DomainAsset", on_delete=models.PROTECT, related_name="reminders"
    )
    cycle_expires_on = models.DateField()
    status = models.CharField(max_length=16, default="open", choices=REMINDER_STATUSES)
    current_level_days = models.PositiveIntegerField(default=0)
    # Start of the current unhandled stretch; reset when a new level reopens an acknowledged item.
    opened_at = models.DateTimeField()
    acknowledged_at = models.DateTimeField(null=True)
    acknowledged_by = models.CharField(max_length=80, blank=True)
    escalated_at = models.DateTimeField(null=True)
    closed_at = models.DateTimeField(null=True)
    close_reason = models.CharField(max_length=24, blank=True)
    version = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["cycle_expires_on", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["asset", "cycle_expires_on"], name="unique_reminder_cycle"
            )
        ]


class ReminderScan(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    scan_date = models.DateField()
    status = models.CharField(
        max_length=12,
        default="queued",
        choices=[
            ("queued", "排队中"),
            ("running", "扫描中"),
            ("success", "成功"),
            ("failed", "失败"),
        ],
    )
    requested_by = models.CharField(max_length=80, default="scheduler")
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True)
    finished_at = models.DateTimeField(null=True)
    lease_until = models.DateTimeField(null=True)
    stats = models.JSONField(default=dict)
    error_code = models.CharField(max_length=40, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["scan_date"],
                condition=models.Q(status__in=["queued", "running"]),
                name="one_active_scan_per_day",
            )
        ]


class NotificationTask(models.Model):
    """One outbound email; events link to the task that carried them."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(
        max_length=8,
        choices=[("owner", "负责人提醒"), ("admins", "管理员提醒"), ("test", "测试邮件")],
    )
    recipients = models.JSONField(default=list)
    subject = models.CharField(max_length=200)
    body = models.TextField()
    status = models.CharField(
        max_length=12,
        default="queued",
        choices=[
            ("queued", "排队中"),
            ("sending", "发送中"),
            ("sent", "已发送"),
            ("failed", "发送失败"),
            ("suppressed", "通知未启用，已抑制"),
        ],
    )
    attempts = models.PositiveIntegerField(default=0)
    next_attempt_at = models.DateTimeField(default=timezone.now)
    lease_until = models.DateTimeField(null=True)
    last_error_code = models.CharField(max_length=40, blank=True)
    sent_at = models.DateTimeField(null=True)
    requested_by = models.CharField(max_length=80, default="scheduler")
    scan = models.ForeignKey(
        ReminderScan, null=True, on_delete=models.PROTECT, related_name="tasks"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]


class ReminderEvent(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    reminder = models.ForeignKey(ExpiryReminder, related_name="events", on_delete=models.PROTECT)
    kind = models.CharField(max_length=16, choices=EVENT_KINDS)
    level_days = models.PositiveIntegerField(null=True)
    audience = models.CharField(
        max_length=8, default="owner", choices=[("owner", "负责人"), ("admins", "域名管理员")]
    )
    backfilled = models.BooleanField(default=False)
    scan = models.ForeignKey(
        ReminderScan, null=True, on_delete=models.PROTECT, related_name="events"
    )
    scan_date = models.DateField(null=True)
    actor = models.CharField(max_length=80)
    note = models.CharField(max_length=1000, blank=True)
    task = models.ForeignKey(
        NotificationTask, null=True, on_delete=models.SET_NULL, related_name="events"
    )
    occurred_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["occurred_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["reminder", "level_days"],
                condition=models.Q(kind="level"),
                name="unique_level_event",
            ),
            models.UniqueConstraint(
                fields=["reminder", "scan_date"],
                condition=models.Q(kind="digest"),
                name="unique_digest_event",
            ),
            models.UniqueConstraint(
                fields=["reminder", "scan_date"],
                condition=models.Q(kind="escalated"),
                name="unique_escalated_event",
            ),
        ]


class ChannelStatus(models.Model):
    name = models.CharField(max_length=40, primary_key=True)
    configured = models.BooleanField(default=False)
    checked_at = models.DateTimeField(null=True)
    last_success_at = models.DateTimeField(null=True)
    last_failure_at = models.DateTimeField(null=True)
    last_error_code = models.CharField(max_length=40, blank=True)
    consecutive_failures = models.PositiveIntegerField(default=0)
