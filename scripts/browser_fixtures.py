"""Run via manage.py shell in APP_ENV=test; never expose fixtures over an API."""

import json
import os
import re
import secrets
from datetime import timedelta
from pathlib import Path

from accounts.models import ProjectGrant, SecurityProfile
from cloudsync.models import CloudAccount, DomainAsset, RenewalEvent, RenewalRequest, SyncRun
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from inventory.models import Project
from reminders.models import ExpiryReminder, NotificationTask, ReminderEvent, ReminderScan
from reminders.service import run_scan_now

path = Path("/tmp/domain_browser_fixtures.json")
if settings.APP_ENV != "test":
    raise RuntimeError("Browser fixtures require explicit test mode.")
if os.environ.get("FIXTURE_ACTION") == "delete":
    data = json.loads(path.read_text())
    if not re.fullmatch(r"e2e-[a-f0-9]{12}-", data["prefix"]):
        raise RuntimeError("Unexpected fixture prefix; refusing cleanup.")
    users = get_user_model().objects.filter(username__startswith=data["prefix"])
    ids = {str(value) for value in users.values_list("pk", flat=True)}
    with transaction.atomic():
        RenewalEvent.objects.filter(
            renewal__asset__account__slug__startswith=data["prefix"]
        ).delete()
        RenewalRequest.objects.filter(asset__account__slug__startswith=data["prefix"]).delete()
        ReminderEvent.objects.filter(
            reminder__asset__account__slug__startswith=data["prefix"]
        ).delete()
        ExpiryReminder.objects.filter(asset__account__slug__startswith=data["prefix"]).delete()
        scan_ids = data.get("reminders", {}).get("scan_ids", [])
        NotificationTask.objects.filter(
            Q(scan_id__in=scan_ids) | Q(requested_by__startswith=data["prefix"])
        ).delete()
        ReminderScan.objects.filter(pk__in=scan_ids).delete()
        DomainAsset.objects.filter(account__slug__startswith=data["prefix"]).delete()
        SyncRun.objects.filter(account__slug__startswith=data["prefix"]).delete()
        CloudAccount.objects.filter(slug__startswith=data["prefix"]).delete()
        for session in Session.objects.all():
            if session.get_decoded().get("_auth_user_id") in ids:
                session.delete()
        users.delete()
    path.unlink()
    print("Browser fixture accounts and sessions removed.")
else:
    prefix = "e2e-" + secrets.token_hex(6) + "-"
    data = {"prefix": prefix, "accounts": {}}
    with path.open("x") as handle, transaction.atomic():
        path.chmod(0o600)
        for name in [
            "inventory",
            "failure",
            "responsive",
            "login",
            "security",
            "cloud",
            "cloudreader",
            "business",
            "reviewer",
        ]:
            password = secrets.token_urlsafe(20)
            username = prefix + name
            user = get_user_model().objects.create_user(username=username, password=password)
            SecurityProfile.objects.create(
                user=user,
                role="security_admin"
                if name == "security"
                else "approver"
                if name == "reviewer"
                else "owner"
                if name == "cloudreader"
                else "domain_admin",
                all_projects=name not in {"security", "cloudreader", "reviewer"},
                must_change_password=name == "login",
            )
            data["accounts"][name] = {"username": username, "password": password}
        # The fixture brings its own projects instead of borrowing seed_demo's: production-shaped
        # stacks carry no demo data, and the browser checks must still run against them.
        project, _ = Project.objects.get_or_create(name=prefix + "项目一")
        other, _ = Project.objects.get_or_create(name=prefix + "项目二")
        cloud = CloudAccount.objects.create(
            slug=prefix + "cloud",
            name="浏览器测试云连接",
            default_project=project,
            last_success_at=timezone.now() - timedelta(days=2),
        )
        reader = get_user_model().objects.get(username=prefix + "cloudreader")
        reader.email = prefix + "cloudreader@example.com"
        reader.save(update_fields=["email"])
        DomainAsset.objects.create(
            account=cloud,
            project_scope=project,
            name="browser-alpha.example",
            expires_on=timezone.localdate() + timedelta(days=12),
            last_seen_at=timezone.now() - timedelta(days=2),
            auto_renew=True,
            responsible_user=reader,
            owner=reader.username,
        )
        gamma = DomainAsset.objects.create(
            account=cloud,
            project_scope=project,
            name="browser-gamma.example",
            expires_on=timezone.localdate() + timedelta(days=3),
            last_seen_at=timezone.now(),
            auto_renew=False,
        )
        hidden = DomainAsset.objects.create(
            account=cloud,
            project_scope=other,
            name="browser-beta.example",
            expires_on=None,
            last_seen_at=timezone.now(),
            auto_renew=None,
        )
        SyncRun.objects.create(
            account=cloud,
            status="failed",
            pages=1,
            items=1,
            error_code="provider_unavailable",
            finished_at=timezone.now(),
        )
        # A second vendor with no assets: the connections page must label each vendor without
        # changing the asset counts the other specs assert.
        CloudAccount.objects.create(
            slug=prefix + "tencent",
            name="浏览器测试腾讯云连接",
            provider="tencent",
            default_project=project,
        )
        ProjectGrant.objects.create(
            user=get_user_model().objects.get(username=prefix + "cloudreader"), project=project
        )
        ProjectGrant.objects.create(
            user=get_user_model().objects.get(username=prefix + "reviewer"), project=project
        )
        first = run_scan_now(requested_by="fixtures")
        ExpiryReminder.objects.filter(asset=gamma).update(
            opened_at=timezone.now() - timedelta(days=5)
        )
        second = run_scan_now(requested_by="fixtures")
        ReminderScan.objects.filter(pk__in=[first, second]).update(
            created_at=timezone.now() - timedelta(minutes=5)
        )
        data["cloud"] = {"hidden_asset_id": str(hidden.pk)}
        data["reminders"] = {"scan_ids": [str(first), str(second)]}
        json.dump(data, handle)
    print("Private browser fixtures created. No credential values printed.")
