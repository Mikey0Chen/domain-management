import json
import os
import secrets
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from inventory.models import AuditEvent

from accounts.models import SecurityProfile


class Command(BaseCommand):
    help = "Create separate initial administrators and write passwords to a private file."

    def add_arguments(self, parser):
        parser.add_argument("--output", required=True)

    def handle(self, *args, **options):
        path = Path(options["output"])
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError as exc:
            raise CommandError(
                "Output file already exists; refusing to overwrite credentials."
            ) from exc
        try:
            with os.fdopen(fd, "w") as handle, transaction.atomic():
                if SecurityProfile.objects.exists():
                    raise CommandError(
                        "Accounts already exist; bootstrap can only run on an empty account set."
                    )
                credentials = []
                for username, role, label in [
                    ("domain-admin", "domain_admin", "域名管理员"),
                    ("security-admin", "security_admin", "安全管理员"),
                ]:
                    password = secrets.token_urlsafe(20)
                    user = get_user_model().objects.create_user(
                        username=username,
                        password=password,
                        first_name=label,
                    )
                    SecurityProfile.objects.create(
                        user=user, role=role, all_projects=role == "domain_admin"
                    )
                    AuditEvent.objects.create(
                        actor="bootstrap_access",
                        action="account.bootstrap",
                        object_type="account",
                        object_id=str(user.pk),
                        changes={"role": role},
                    )
                    credentials.append(
                        {"username": username, "initial_password": password, "role": label}
                    )
                json.dump(
                    {
                        "accounts": credentials,
                        "instruction": "首次登录须更换初始密码，之后使用账号密码登录。",
                    },
                    handle,
                    ensure_ascii=False,
                    indent=2,
                )
        except Exception:
            path.unlink(missing_ok=True)
            raise
        self.stdout.write(
            "Initial accounts created. Credentials are only in the requested private file."
        )
