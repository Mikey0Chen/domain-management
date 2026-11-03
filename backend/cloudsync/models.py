import uuid

from django.conf import settings
from django.core.validators import RegexValidator
from django.db import models
from django.utils import timezone


class CloudAccount(models.Model):
    # One connection reads one vendor's domain registrations; the vendor decides which client
    # and credential schema the worker uses. Assets, reminders and renewals stay vendor-neutral.
    PROVIDERS = [("aliyun", "阿里云"), ("tencent", "腾讯云")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    slug = models.CharField(
        max_length=40, unique=True, validators=[RegexValidator(r"^[a-z0-9-]+$")]
    )
    name = models.CharField(max_length=80)
    provider = models.CharField(max_length=16, choices=PROVIDERS, default="aliyun")
    default_project = models.ForeignKey("inventory.Project", on_delete=models.PROTECT)
    enabled = models.BooleanField(default=False)
    next_sync_at = models.DateTimeField(default=timezone.now)
    last_success_at = models.DateTimeField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name", "id"]


class DomainAsset(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    account = models.ForeignKey(CloudAccount, on_delete=models.PROTECT, related_name="assets")
    name = models.CharField(max_length=253)
    instance_id = models.CharField(max_length=128, blank=True)
    project_scope = models.ForeignKey("inventory.Project", on_delete=models.PROTECT)
    owner = models.CharField(max_length=80, blank=True)
    purpose = models.CharField(max_length=240, blank=True)
    responsible_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        on_delete=models.PROTECT,
        related_name="responsible_domains",
    )
    importance = models.CharField(max_length=16, default="normal")
    tags = models.JSONField(default=list)
    notes = models.TextField(blank=True)
    business_version = models.PositiveIntegerField(default=1)
    expires_on = models.DateField(null=True)
    registered_on = models.DateField(null=True)
    auto_renew = models.BooleanField(null=True)
    domain_status = models.CharField(max_length=40, blank=True)
    last_seen_at = models.DateTimeField()
    missing_since = models.DateTimeField(null=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name", "id"]
        constraints = [
            models.UniqueConstraint(fields=["account", "name"], name="unique_account_domain")
        ]


class SyncRun(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    account = models.ForeignKey(CloudAccount, on_delete=models.PROTECT, related_name="runs")
    status = models.CharField(
        max_length=16,
        default="queued",
        choices=[
            ("queued", "排队中"),
            ("running", "同步中"),
            ("success", "成功"),
            ("failed", "失败"),
        ],
    )
    requested_by = models.CharField(max_length=80, default="scheduler")
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True)
    finished_at = models.DateTimeField(null=True)
    lease_until = models.DateTimeField(null=True)
    pages = models.PositiveIntegerField(default=0)
    items = models.PositiveIntegerField(default=0)
    request_ids = models.JSONField(default=list)
    error_code = models.CharField(max_length=40, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["account"],
                condition=models.Q(status__in=["queued", "running"]),
                name="one_active_sync_per_account",
            )
        ]


ACTIVE_RENEWAL_STATUSES = ["pending", "approved", "verifying", "observing"]


class RenewalRequest(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    asset = models.ForeignKey(DomainAsset, on_delete=models.PROTECT, related_name="renewals")
    domain_name = models.CharField(max_length=253)
    requester = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    submission_key = models.UUIDField(unique=True)
    decision = models.CharField(max_length=12, choices=[("renew", "续费"), ("abandon", "放弃")])
    reason = models.CharField(max_length=1000)
    baseline_expires_on = models.DateField()
    status = models.CharField(
        max_length=16,
        default="pending",
        choices=[
            ("pending", "待审批"),
            ("approved", "待执行"),
            ("rejected", "已退回"),
            ("verifying", "待核验"),
            ("verified", "已核验"),
            ("observing", "待到期观察"),
            ("cancelled", "已撤销"),
        ],
    )
    version = models.PositiveIntegerField(default=1)
    execution_registered_at = models.DateTimeField(null=True)
    verified_at = models.DateTimeField(null=True)
    verified_expires_on = models.DateField(null=True)
    verification_run = models.ForeignKey(SyncRun, null=True, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["domain_name"],
                condition=models.Q(status__in=ACTIVE_RENEWAL_STATUSES),
                name="one_active_renewal_per_domain",
            )
        ]


class RenewalEvent(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    renewal = models.ForeignKey(RenewalRequest, related_name="events", on_delete=models.PROTECT)
    actor = models.CharField(max_length=150)
    action = models.CharField(max_length=24)
    note = models.CharField(max_length=1000)
    occurred_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["occurred_at", "id"]
