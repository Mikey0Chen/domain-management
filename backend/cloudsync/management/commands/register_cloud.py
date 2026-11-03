import re

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from inventory.models import AuditEvent, Project

from cloudsync.models import CloudAccount


class Command(BaseCommand):
    help = "Register a read-only cloud connection; configure credentials separately on the worker."

    def add_arguments(self, parser):
        parser.add_argument("slug")
        parser.add_argument("--name", required=True)
        parser.add_argument("--project", required=True)
        parser.add_argument(
            "--provider",
            choices=[key for key, _ in CloudAccount.PROVIDERS],
            default="aliyun",
            help="Cloud vendor the connection reads from (default: aliyun).",
        )
        parser.add_argument("--enable", action="store_true")

    def handle(self, *args, **options):
        if not re.fullmatch(r"[a-z0-9-]{1,40}", options["slug"]):
            raise CommandError(
                "Use a lowercase alphanumeric connection slug with optional hyphens."
            )
        if not all(1 <= len(options[key]) <= 80 for key in ("name", "project")):
            raise CommandError("Name and project must contain 1 to 80 characters.")
        with transaction.atomic():
            if CloudAccount.objects.filter(slug=options["slug"]).exists():
                raise CommandError("Connection already exists; refusing to overwrite it.")
            project, _ = Project.objects.get_or_create(name=options["project"])
            account = CloudAccount.objects.create(
                slug=options["slug"],
                name=options["name"],
                provider=options["provider"],
                default_project=project,
                enabled=options["enable"],
            )
            AuditEvent.objects.create(
                actor="register_cloud",
                action="cloud.account_registered",
                object_type="cloud_account",
                object_id=str(account.pk),
                changes={
                    "enabled": account.enabled,
                    "project_id": str(project.pk),
                    "provider": account.provider,
                },
            )
        self.stdout.write(
            "Connection registered. Credentials must be configured on the worker only."
        )
