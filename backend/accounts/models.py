from django.conf import settings
from django.db import models


class SecurityProfile(models.Model):
    ROLE_CHOICES = [
        ("system_admin", "系统管理员"),
        ("security_admin", "安全管理员"),
        ("domain_admin", "域名管理员"),
        ("owner", "业务负责人"),
        ("approver", "续费审批人"),
        ("auditor", "审计员"),
    ]
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    role = models.CharField(max_length=24, choices=ROLE_CHOICES, default="owner")
    all_projects = models.BooleanField(default=False)
    auth_version = models.PositiveIntegerField(default=1)
    must_change_password = models.BooleanField(default=True)
    # Legacy encrypted fields retained for upgrade rollback; no authentication path reads them.
    mfa_secret = models.TextField(blank=True)
    pending_mfa_secret = models.TextField(blank=True)
    pending_mfa_until = models.DateTimeField(null=True)
    last_mfa_step = models.BigIntegerField(default=-1)


class ProjectGrant(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    project = models.ForeignKey(
        "inventory.Project", related_name="grants", on_delete=models.CASCADE
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "project"], name="unique_user_project_grant")
        ]


class AuthThrottle(models.Model):
    key = models.CharField(max_length=64, primary_key=True)
    attempts = models.PositiveIntegerField(default=0)
    window_start = models.DateTimeField()
