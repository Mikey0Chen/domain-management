"""Daily expiry scan, de-duplicated reminders and the outbound notification queue."""

from datetime import timedelta

from cloudsync.models import DomainAsset
from cloudsync.ownership import responsible_valid
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.utils import timezone
from inventory.models import AuditEvent, ServiceHeartbeat

from .channel import channel_configured, deliver
from .content import render
from .models import (
    ACTIVE_REMINDER_STATUSES,
    NOTIFIABLE_KINDS,
    ChannelStatus,
    ExpiryReminder,
    NotificationTask,
    ReminderEvent,
    ReminderRule,
    ReminderScan,
)

WORKER = "reminder_worker"
BACKOFF_MINUTES = [1, 5, 15, 60, 240]
MAX_ATTEMPTS = len(BACKOFF_MINUTES)
SCAN_LEASE = timedelta(minutes=10)
TASK_LEASE = timedelta(minutes=2)
HEARTBEAT_EVERY = 50


def workdays_between(start, end):
    """Count Monday–Friday days in (start, end]; the company calendar is a later integration."""
    count = 0
    day = start
    while day < end:
        day += timedelta(days=1)
        if day.weekday() < 5:
            count += 1
    return count


def effective_level(levels, days_remaining):
    """The most urgent configured threshold already crossed; 0 once expired or due today."""
    if days_remaining <= 0:
        return 0
    crossed = [level for level in levels if level >= days_remaining]
    return min(crossed) if crossed else None


def audit(action, object_type, object_id, outcome="success", changes=None, actor=WORKER):
    AuditEvent.objects.create(
        actor=actor,
        action=action,
        object_type=object_type,
        object_id=str(object_id),
        outcome=outcome,
        changes=changes or {},
    )


def pulse():
    ServiceHeartbeat.objects.update_or_create(name="worker", defaults={"last_seen": timezone.now()})


def run_once(now=None):
    """One worker iteration: channel probe, due scan, one delivery attempt."""
    now = now or timezone.now()
    refresh_channel_status(now)
    scan_if_due(now)
    deliver_next(now)


def refresh_channel_status(now):
    ChannelStatus.objects.update_or_create(
        name="smtp", defaults={"configured": channel_configured(), "checked_at": now}
    )


def scan_if_due(now):
    rule = ReminderRule.current()
    local = timezone.localtime(now)
    today = local.date()
    if not ReminderScan.objects.filter(scan_date=today, status="success").exists():
        never_succeeded = not ReminderScan.objects.filter(status="success").exists()
        if never_succeeded or local.time() >= rule.scan_time:
            try:
                with transaction.atomic():
                    ReminderScan.objects.create(scan_date=today)
            except IntegrityError:
                pass
    scan = claim_scan(now)
    if scan is None:
        return False
    try:
        run_scan(scan, now)
    except Exception:
        # Unexpected errors are classified only; their text could include data we do not log.
        finish_scan(scan.pk, "failed", error_code="internal_error")
        return False
    return True


def claim_scan(now):
    with transaction.atomic():
        scan = (
            ReminderScan.objects.select_for_update(skip_locked=True)
            .filter(Q(status="queued") | Q(status="running", lease_until__lte=now))
            .order_by("created_at", "id")
            .first()
        )
        if scan is None:
            return None
        if scan.status == "running":
            scan.status, scan.error_code, scan.finished_at = "failed", "worker_interrupted", now
            scan.save(update_fields=["status", "error_code", "finished_at"])
            audit("reminder.scan_interrupted", "reminder_scan", scan.pk, outcome="failed")
            return None
        scan.status, scan.started_at, scan.lease_until = "running", now, now + SCAN_LEASE
        scan.save(update_fields=["status", "started_at", "lease_until"])
        audit(
            "reminder.scan_started",
            "reminder_scan",
            scan.pk,
            changes={"requested_by": scan.requested_by},
        )
        return scan


def finish_scan(scan_id, status, stats=None, error_code=""):
    with transaction.atomic():
        scan = ReminderScan.objects.select_for_update().get(pk=scan_id)
        if scan.status != "running":
            return
        scan.status, scan.finished_at, scan.error_code = status, timezone.now(), error_code
        scan.stats = stats or {}
        scan.save(update_fields=["status", "finished_at", "error_code", "stats"])
        audit(
            "reminder.scan_succeeded" if status == "success" else "reminder.scan_failed",
            "reminder_scan",
            scan.pk,
            outcome="success" if status == "success" else "failed",
            changes={"stats": scan.stats, "error_code": error_code},
        )


def run_scan(scan, now=None):
    now = now or timezone.now()
    rule = ReminderRule.current()
    today = timezone.localtime(now).date()
    horizon = today + timedelta(days=max(rule.levels or [0]))
    ids = list(
        DomainAsset.objects.filter(expires_on__isnull=False, expires_on__lte=horizon)
        .order_by("pk")
        .values_list("pk", flat=True)
    )
    events = 0
    for index, asset_id in enumerate(ids, start=1):
        with transaction.atomic():
            asset = DomainAsset.objects.select_for_update().get(pk=asset_id)
            events += process_asset(asset, rule, today, now, scan)
        if index % HEARTBEAT_EVERY == 0:
            pulse()
    closed = close_stale_cycles(now, scan)
    tasks = build_tasks(rule, now, scan)
    finish_scan(
        scan.pk,
        "success",
        {"assets": len(ids), "events": events, "closed": closed, "tasks": tasks},
    )


def run_scan_now(requested_by="manual", now=None):
    """Synchronous scan for fixtures and tests; the worker path goes through scan_if_due."""
    now = now or timezone.now()
    with transaction.atomic():
        scan = ReminderScan.objects.create(
            scan_date=timezone.localtime(now).date(),
            requested_by=requested_by,
            status="running",
            started_at=now,
            lease_until=now + SCAN_LEASE,
        )
    run_scan(scan, now)
    return scan.pk


def process_asset(asset, rule, today, now, scan):
    """Runs with the asset row locked; returns the number of worker events created."""
    created = 0
    days_remaining = (asset.expires_on - today).days
    level = effective_level(rule.levels, days_remaining)
    if level is None:
        return 0
    stale = (
        ExpiryReminder.objects.select_for_update()
        .filter(asset=asset, status__in=ACTIVE_REMINDER_STATUSES)
        .exclude(cycle_expires_on=asset.expires_on)
    )
    for other in stale:
        close_reminder(other, "cycle_rolled", now, scan)
        created += 1
    reminder, _ = ExpiryReminder.objects.get_or_create(
        asset=asset, cycle_expires_on=asset.expires_on, defaults={"opened_at": now}
    )
    reminder = ExpiryReminder.objects.select_for_update().get(pk=reminder.pk)
    if reminder.status == "closed":
        # A previously closed cycle date became current again; reopen rather than duplicate.
        reminder.status, reminder.opened_at, reminder.escalated_at = "open", now, None
        reminder.closed_at, reminder.close_reason = None, ""
        reminder.version += 1
        ReminderEvent.objects.create(
            reminder=reminder,
            kind="reopened",
            level_days=level,
            scan=scan,
            scan_date=today,
            actor=WORKER,
            note="cycle_restored",
        )
        created += 1
    owner_email = asset.responsible_user.email if responsible_valid(asset) else ""
    audience = "owner" if owner_email else "admins"
    if not ReminderEvent.objects.filter(reminder=reminder, kind="level", level_days=level).exists():
        ReminderEvent.objects.create(
            reminder=reminder,
            kind="level",
            level_days=level,
            audience=audience,
            backfilled=days_remaining < level,
            scan=scan,
            scan_date=today,
            actor=WORKER,
        )
        created += 1
        if reminder.status == "acknowledged":
            reminder.status, reminder.opened_at, reminder.escalated_at = "open", now, None
            reminder.version += 1
            ReminderEvent.objects.create(
                reminder=reminder,
                kind="reopened",
                level_days=level,
                audience=audience,
                scan=scan,
                scan_date=today,
                actor=WORKER,
            )
            created += 1
    reminder.current_level_days = level
    if (
        reminder.status == "open"
        and reminder.escalated_at is None
        and workdays_between(timezone.localtime(reminder.opened_at).date(), today)
        >= rule.escalation_workdays
    ):
        reminder.escalated_at = now
        if not ReminderEvent.objects.filter(
            reminder=reminder, kind="escalated", scan_date=today
        ).exists():
            ReminderEvent.objects.create(
                reminder=reminder,
                kind="escalated",
                level_days=level,
                audience="admins",
                scan=scan,
                scan_date=today,
                actor=WORKER,
            )
            created += 1
    if (
        days_remaining <= rule.digest_within_days
        and not ReminderEvent.objects.filter(
            reminder=reminder, kind="digest", scan_date=today
        ).exists()
    ):
        ReminderEvent.objects.create(
            reminder=reminder,
            kind="digest",
            level_days=level,
            audience=audience,
            scan=scan,
            scan_date=today,
            actor=WORKER,
        )
        created += 1
    reminder.save(
        update_fields=[
            "status",
            "current_level_days",
            "opened_at",
            "escalated_at",
            "closed_at",
            "close_reason",
            "version",
        ]
    )
    return created


def close_reminder(reminder, reason, now, scan=None, actor=WORKER):
    reminder.status, reminder.closed_at, reminder.close_reason = "closed", now, reason
    reminder.version += 1
    reminder.save(update_fields=["status", "closed_at", "close_reason", "version"])
    ReminderEvent.objects.create(
        reminder=reminder,
        kind="closed",
        scan=scan,
        scan_date=timezone.localtime(now).date() if scan else None,
        actor=actor,
        note=reason,
    )
    audit(
        "reminder.closed",
        "expiry_reminder",
        reminder.pk,
        changes={"reason": reason, "cycle": str(reminder.cycle_expires_on)},
        actor=actor,
    )


def close_stale_cycles(now, scan):
    """Close active reminders whose cycle no longer matches the asset's known expiry date."""
    stale = list(
        ExpiryReminder.objects.filter(status__in=ACTIVE_REMINDER_STATUSES)
        .filter(Q(asset__expires_on__isnull=True) | ~Q(cycle_expires_on=F("asset__expires_on")))
        .order_by("asset_id", "pk")
        .values_list("pk", "asset_id")
    )
    closed = 0
    for reminder_id, asset_id in stale:
        with transaction.atomic():
            asset = DomainAsset.objects.select_for_update().get(pk=asset_id)
            reminder = ExpiryReminder.objects.select_for_update().get(pk=reminder_id)
            if (
                reminder.status not in ACTIVE_REMINDER_STATUSES
                or reminder.cycle_expires_on == asset.expires_on
            ):
                continue
            reason = "cycle_rolled" if asset.expires_on else "expiry_unknown"
            close_reminder(reminder, reason, now, scan)
            closed += 1
    return closed


def on_expiry_changed(asset, now):
    """Called by cloud sync inside its transaction while the asset row is locked."""
    stale = (
        ExpiryReminder.objects.select_for_update()
        .filter(asset=asset, status__in=ACTIVE_REMINDER_STATUSES)
        .exclude(cycle_expires_on=asset.expires_on)
    )
    for reminder in stale:
        reason = "cycle_rolled" if asset.expires_on else "expiry_unknown"
        close_reminder(reminder, reason, now, actor="sync_worker")


def build_tasks(rule, now, scan=None, requested_by="scheduler"):
    """Create one email per recipient group from events that no task has carried yet."""
    events = list(
        ReminderEvent.objects.filter(kind__in=NOTIFIABLE_KINDS, task__isnull=True)
        .select_related("reminder__asset__responsible_user", "reminder__asset__project_scope")
        .order_by("occurred_at", "id")
    )
    groups = {}
    for event in events:
        asset = event.reminder.asset
        email = asset.responsible_user.email if asset.responsible_user_id else ""
        if event.audience == "owner" and email and responsible_valid(asset):
            groups.setdefault(("owner", email), []).append(event)
        else:
            groups.setdefault(("admins", ""), []).append(event)
    created = 0
    for (kind, email), items in groups.items():
        recipients = [email] if kind == "owner" else list(rule.admin_recipients)
        if not recipients:
            # Events stay unlinked and are carried once recipients are configured.
            continue
        subject, body = render(kind, items, rule, now)
        status = "queued" if settings.ENABLE_NOTIFICATIONS else "suppressed"
        with transaction.atomic():
            task = NotificationTask.objects.create(
                kind=kind,
                recipients=recipients,
                subject=subject,
                body=body,
                status=status,
                next_attempt_at=now,
                requested_by=requested_by,
                scan=scan,
            )
            ReminderEvent.objects.filter(
                pk__in=[item.pk for item in items], task__isnull=True
            ).update(task=task)
            audit(
                "notify.queued" if status == "queued" else "notify.suppressed",
                "notification_task",
                task.pk,
                changes={"kind": kind, "events": len(items), "recipients": len(recipients)},
            )
        created += 1
    return created


def deliver_next(now=None):
    now = now or timezone.now()
    with transaction.atomic():
        task = (
            NotificationTask.objects.select_for_update(skip_locked=True)
            .filter(
                Q(status="queued", next_attempt_at__lte=now)
                | Q(status="sending", lease_until__lte=now)
            )
            .order_by("next_attempt_at", "created_at", "id")
            .first()
        )
        if task is None:
            return False
        if task.status == "sending":
            # Delivery outcome is unknown; a retry could duplicate, so operators decide.
            task.status, task.last_error_code = "failed", "worker_interrupted"
            task.save(update_fields=["status", "last_error_code"])
            audit(
                "notify.failed",
                "notification_task",
                task.pk,
                outcome="failed",
                changes={"error_code": "worker_interrupted", "attempts": task.attempts},
            )
            return True
        task.status, task.lease_until = "sending", now + TASK_LEASE
        task.save(update_fields=["status", "lease_until"])
    error_code = deliver(task)
    with transaction.atomic():
        task = NotificationTask.objects.select_for_update().get(pk=task.pk)
        if task.status != "sending":
            return True
        finished = timezone.now()
        status = ChannelStatus.objects.select_for_update().filter(name="smtp").first()
        status = status or ChannelStatus(name="smtp")
        if error_code is None:
            task.status, task.sent_at, task.last_error_code = "sent", finished, ""
            task.lease_until = None
            task.save(update_fields=["status", "sent_at", "last_error_code", "lease_until"])
            status.last_success_at, status.last_error_code = finished, ""
            status.consecutive_failures, status.configured = 0, True
            audit(
                "notify.sent",
                "notification_task",
                task.pk,
                changes={"kind": task.kind, "recipients": len(task.recipients)},
            )
        else:
            task.attempts += 1
            task.last_error_code, task.lease_until = error_code, None
            if task.attempts >= MAX_ATTEMPTS:
                task.status = "failed"
                action = "notify.failed"
            else:
                task.status = "queued"
                task.next_attempt_at = finished + timedelta(
                    minutes=BACKOFF_MINUTES[task.attempts - 1]
                )
                action = "notify.retry_scheduled"
            task.save(
                update_fields=[
                    "status",
                    "attempts",
                    "last_error_code",
                    "next_attempt_at",
                    "lease_until",
                ]
            )
            status.last_failure_at, status.last_error_code = finished, error_code
            status.consecutive_failures += 1
            audit(
                action,
                "notification_task",
                task.pk,
                outcome="failed",
                changes={"error_code": error_code, "attempts": task.attempts},
            )
        status.save()
    return True
