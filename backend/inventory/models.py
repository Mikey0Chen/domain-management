import uuid

from django.core.validators import RegexValidator
from django.db import models
from django.utils import timezone


class Project(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=80, unique=True)


class DemoDomain(models.Model):
    """Isolated synthetic records; never a storage target for cloud assets."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(
        max_length=253,
        unique=True,
        validators=[RegexValidator(r"^[a-z0-9-]+\.example$", "仅支持保留的 .example 演示域名")],
    )
    project = models.CharField(max_length=80)
    project_scope = models.ForeignKey(Project, on_delete=models.PROTECT)
    owner = models.CharField(max_length=80, blank=True)
    purpose = models.CharField(max_length=240)
    expires_on = models.DateField()
    auto_renew = models.BooleanField(null=True)
    importance = models.CharField(
        max_length=16,
        choices=[("critical", "关键"), ("normal", "普通"), ("reserve", "品牌保护")],
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["expires_on", "name"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(name__regex=r"^[a-z0-9-]+\.example$"),
                name="demo_domain_reserved_names_only",
            )
        ]


class ServiceHeartbeat(models.Model):
    name = models.CharField(max_length=40, primary_key=True)
    last_seen = models.DateTimeField()


class AuditEvent(models.Model):
    """Development audit envelope; independent retention is a later integration."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    occurred_at = models.DateTimeField(auto_now_add=True)
    request_id = models.UUIDField(null=True)
    actor = models.CharField(max_length=80)
    role = models.CharField(max_length=24, blank=True)
    source_ip = models.GenericIPAddressField(null=True)
    changes = models.JSONField(default=dict)
    action = models.CharField(max_length=80)
    object_type = models.CharField(max_length=40)
    object_id = models.CharField(max_length=80, blank=True)
    outcome = models.CharField(max_length=20, default="success")

    class Meta:
        ordering = ["-occurred_at"]


class AuditForward(models.Model):
    """Delivery bookkeeping for central audit forwarding; one row per audit event.

    The row is created in the same transaction as the audit event, so while a sink is
    configured a business write cannot commit without a durable forwarding record. Delivery is
    at-least-once; the event id travels with the payload so the sink can de-duplicate.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    event = models.OneToOneField(AuditEvent, on_delete=models.PROTECT, related_name="forward")
    sink = models.CharField(max_length=12, choices=[("http", "HTTP"), ("syslog", "Syslog")])
    status = models.CharField(
        max_length=12,
        default="pending",
        choices=[
            ("pending", "排队中"),
            ("sending", "发送中"),
            ("sent", "已转存"),
            ("failed", "转存失败"),
        ],
    )
    attempts = models.PositiveIntegerField(default=0)
    next_attempt_at = models.DateTimeField(default=timezone.now)
    lease_until = models.DateTimeField(null=True)
    last_error_code = models.CharField(max_length=40, blank=True)
    delivered_at = models.DateTimeField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]


class AlertState(models.Model):
    """Operational alert lifecycle per condition; delivery is by email with a silence window."""

    key = models.CharField(max_length=40, primary_key=True)
    active = models.BooleanField(default=False)
    since = models.DateTimeField(null=True)
    last_sent_at = models.DateTimeField(null=True)
    last_attempt_at = models.DateTimeField(null=True)
    last_error_code = models.CharField(max_length=40, blank=True)
    detail = models.JSONField(default=dict)
    updated_at = models.DateTimeField(auto_now=True)
