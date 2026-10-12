from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from inventory.models import AuditEvent, DemoDomain, Project

SAMPLES = [
    ("atlas.example", "企业官网", "网站团队", "公司官网与品牌入口", 6, False, "critical"),
    ("bridge.example", "客户平台", "平台团队", "客户服务平台", 18, True, "critical"),
    ("north.example", "品牌资产", "", "品牌保护，暂未分配负责人", 28, None, "reserve"),
    ("studio.example", "设计中心", "设计团队", "设计资源展示", 72, True, "normal"),
    ("mailbox.example", "办公服务", "基础设施团队", "企业邮件服务用途示例", 156, True, "critical"),
    ("harbor.example", "品牌资产", "行政团队", "长期保留的品牌域名", 260, None, "reserve"),
    ("legacy.example", "历史项目", "", "历史项目，需确认后续处理", -3, False, "normal"),
    ("orbit.example", "研发平台", "研发团队", "研发内部工具", 95, True, "normal"),
]


class Command(BaseCommand):
    help = "Create reserved .example sample records without overwriting existing records."

    def handle(self, *args, **options):
        if not settings.ENABLE_DEMO or settings.APP_ENV not in {"development", "test"}:
            raise CommandError("Demo data is disabled.")
        created = 0
        with transaction.atomic():
            for name, project, owner, purpose, days, auto_renew, importance in SAMPLES:
                scope, _ = Project.objects.get_or_create(name=project)
                _, added = DemoDomain.objects.get_or_create(
                    name=name,
                    defaults={
                        "project": project,
                        "project_scope": scope,
                        "owner": owner,
                        "purpose": purpose,
                        "expires_on": timezone.localdate() + timedelta(days=days),
                        "auto_renew": auto_renew,
                        "importance": importance,
                    },
                )
                created += added
                DemoDomain.objects.filter(name=name, project_scope__isnull=True).update(
                    project_scope=scope
                )
            AuditEvent.objects.create(
                actor="seed_demo", action="demo.seed", object_type="demo_domain"
            )
        self.stdout.write(f"Created {created} demo records. Existing records were preserved.")
