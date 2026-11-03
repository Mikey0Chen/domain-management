import time
from datetime import timedelta

from accounts import audit
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from inventory.models import AuditEvent, ServiceHeartbeat
from reminders.service import on_expiry_changed
from rest_framework.exceptions import PermissionDenied, Throttled

from .models import CloudAccount, DomainAsset, SyncRun
from .provider import AliyunDomains, SyncError, TencentDomains, snapshot
from .verification import verify_snapshot


def provider_for(slug):
    """Build the vendor client a connection was registered with."""
    account = CloudAccount.objects.get(slug=slug)
    clients = {"aliyun": AliyunDomains, "tencent": TencentDomains}
    return clients[account.provider](slug)


def enqueue(account_id, request):
    with transaction.atomic():
        account = CloudAccount.objects.select_for_update().get(pk=account_id)
        if not settings.ENABLE_CLOUD_SYNC or not account.enabled:
            raise PermissionDenied("该连接尚未启用只读同步，请联系运维完成配置。")
        active = account.runs.filter(status__in=["queued", "running"]).first()
        if active:
            return active
        latest = account.runs.first()
        if latest and latest.created_at > timezone.now() - timedelta(seconds=60):
            raise Throttled(wait=60, detail="请至少间隔 60 秒再提交同步。")
        run = SyncRun.objects.create(account=account, requested_by=request.user.username)
        audit.record(request, "cloud.sync_requested", object_type="sync_run", object_id=run.pk)
        return run


def claim():
    now = timezone.now()
    queued = SyncRun.objects.filter(status="queued").values("account_id")
    expired = SyncRun.objects.filter(status="running", lease_until__lte=now).values("account_id")
    with transaction.atomic():
        account = (
            CloudAccount.objects.select_for_update(skip_locked=True)
            .filter(enabled=True)
            .filter(Q(pk__in=queued) | Q(pk__in=expired) | Q(next_sync_at__lte=now))
            .order_by("next_sync_at", "pk")
            .first()
        )
        if not account:
            return None
        run = account.runs.filter(status__in=["queued", "running"]).first()
        if run and run.status == "running":
            if run.lease_until > now:
                return None
            run.status, run.error_code, run.finished_at = "failed", "worker_interrupted", now
            run.save(update_fields=["status", "error_code", "finished_at"])
            AuditEvent.objects.create(
                actor="sync_worker",
                action="cloud.sync_interrupted",
                object_type="sync_run",
                object_id=str(run.pk),
                outcome="failed",
            )
            run = None
        if run is None:
            run = SyncRun.objects.create(account=account)
        run.status, run.started_at, run.lease_until = "running", now, now + timedelta(minutes=5)
        run.save(update_fields=["status", "started_at", "lease_until"])
        account.next_sync_at = now + timedelta(hours=6)
        account.save(update_fields=["next_sync_at"])
        AuditEvent.objects.create(
            actor="sync_worker",
            action="cloud.sync_started",
            object_type="sync_run",
            object_id=str(run.pk),
        )
        return run


def commit_snapshot(run_id, observations):
    account_id = SyncRun.objects.get(pk=run_id).account_id
    with transaction.atomic():
        account = CloudAccount.objects.select_for_update().get(pk=account_id)
        run = SyncRun.objects.select_for_update().get(pk=run_id)
        now = timezone.now()
        if run.status != "running" or run.lease_until <= now or not account.enabled:
            raise SyncError("worker_interrupted")
        # Match batch-edit lock ordering and keep observations/verification atomic.
        list(DomainAsset.objects.select_for_update().filter(account=account).order_by("pk"))
        for item in observations:
            # Never replace owner, purpose or project assignments on an existing asset.
            asset, _ = DomainAsset.objects.get_or_create(
                account=account,
                name=item.name,
                defaults={"project_scope": account.default_project, "last_seen_at": now},
            )
            previous_expiry = asset.expires_on
            asset.instance_id = item.instance_id
            asset.expires_on = item.expires_on
            asset.registered_on = item.registered_on
            asset.auto_renew = item.auto_renew
            asset.domain_status = item.domain_status
            asset.last_seen_at, asset.missing_since = now, None
            asset.save(
                update_fields=[
                    "instance_id",
                    "expires_on",
                    "registered_on",
                    "auto_renew",
                    "domain_status",
                    "last_seen_at",
                    "missing_since",
                    "updated_at",
                ]
            )
            if asset.expires_on != previous_expiry:
                # A changed cloud expiry date ends the current reminder cycle.
                on_expiry_changed(asset, now)
            verify_snapshot(asset, run, now)
        DomainAsset.objects.filter(account=account, missing_since__isnull=True).exclude(
            name__in=[item.name for item in observations]
        ).update(missing_since=now)
        account.last_success_at = now
        account.save(update_fields=["last_success_at"])
        run.status, run.finished_at = "success", now
        run.items = len(observations)
        run.save(update_fields=["status", "finished_at", "items"])
        AuditEvent.objects.create(
            actor="sync_worker",
            action="cloud.sync_succeeded",
            object_type="sync_run",
            object_id=str(run.pk),
            changes={"items": len(observations), "account_id": str(account.pk)},
        )


def fail(run_id, code):
    account_id = SyncRun.objects.get(pk=run_id).account_id
    with transaction.atomic():
        account = CloudAccount.objects.select_for_update().get(pk=account_id)
        run = SyncRun.objects.select_for_update().get(pk=run_id)
        if run.status != "running":
            return
        run.status, run.error_code, run.finished_at = "failed", code, timezone.now()
        run.save(update_fields=["status", "error_code", "finished_at"])
        account.next_sync_at = timezone.now() + timedelta(minutes=15)
        account.save(update_fields=["next_sync_at"])
        AuditEvent.objects.create(
            actor="sync_worker",
            action="cloud.sync_failed",
            object_type="sync_run",
            object_id=str(run.pk),
            outcome="failed",
            changes={"error_code": code},
        )


def run_next(provider_factory=provider_for):
    if not settings.ENABLE_CLOUD_SYNC:
        return False
    run = claim()
    if not run:
        return False
    deadline = time.monotonic() + 240

    def pulse():
        if time.monotonic() > deadline:
            raise SyncError("sync_deadline")
        ServiceHeartbeat.objects.update_or_create(
            name="worker", defaults={"last_seen": timezone.now()}
        )

    def progress(pages, items, request_ids):
        pulse()
        SyncRun.objects.filter(pk=run.pk, status="running").update(
            pages=pages,
            items=items,
            request_ids=request_ids,
        )

    try:
        observations = snapshot(provider_factory(run.account.slug), pulse, progress)
        pulse()
        commit_snapshot(run.pk, observations)
    except SyncError as error:
        fail(run.pk, error.code)
    except Exception:
        # SDK/transport exceptions may contain credentials; never log their text or repr.
        fail(run.pk, "internal_error")
    return True
