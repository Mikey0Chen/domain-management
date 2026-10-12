import uuid

from django.core.validators import RegexValidator
from django.db import models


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
