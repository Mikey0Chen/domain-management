"""Operational alert conditions, checked by the worker and delivered by email.

Each condition has a durable lifecycle row (``AlertState``): a condition that turns true is
"opened" once, re-notified at most once per silence window, and marked resolved when it turns
false. Alert delivery uses the same SMTP channel as reminders; when the channel or the
recipient list is not configured the state row still tracks the condition and the failed
attempt is audited, so the ops status view shows it.
"""

import json
from datetime import timedelta
from pathlib import Path

from cloudsync.models import CloudAccount
from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from reminders.channel import send
from reminders.models import NotificationTask, ReminderScan

from .auditforward import queue_stats
from .models import AlertState, AuditEvent

MONITOR = "monitor_worker"
CHECK_INTERVAL_SECONDS = 60
ALERT_LABELS = {
    "backup_stale": "备份异常",
    "sync_failing": "云同步异常",
    "notify_failures": "通知发送失败",
    "audit_backlog": "审计转存积压",
    "scan_stale": "到期扫描停止",
}


def audit(action, key, outcome="success", changes=None):
    AuditEvent.objects.create(
        actor=MONITOR,
        action=action,
        object_type="alert",
        object_id=key,
        outcome=outcome,
        changes=changes or {},
    )


def backup_status(now):
    """Read the backup state file written by scripts/backup.sh; never raises."""
    path_value = str(settings.BACKUP_STATE_FILE or "").strip()
    if not path_value:
        return {"configured": False}
    result = {"configured": True, "state": "unreadable", "healthy": False}
    try:
        data = json.loads(Path(path_value).read_text())
        if not isinstance(data, dict):
            return result
    except (OSError, ValueError, UnicodeError):
        return result
    result["state"] = str(data.get("status", "")) or "unreadable"
    result["finished_at"] = data.get("finished_at")
    result["file"] = str(data.get("file", ""))[:200]
    result["bytes"] = data.get("bytes")
    result["sha256"] = str(data.get("sha256", ""))[:64]
    result["encrypted"] = bool(data.get("encrypted"))
    result["verified"] = bool(data.get("verified"))
    result["error"] = str(data.get("error", ""))[:200]
    finished = parse_datetime(str(result["finished_at"] or ""))
    if finished is None:
        return result
    result["age_seconds"] = int((now - finished).total_seconds())
    result["healthy"] = (
        result["state"] == "success"
        and result["age_seconds"] <= settings.BACKUP_MAX_AGE_HOURS * 3600
    )
    return result


def backup_condition(now):
    status = backup_status(now)
    if not status["configured"] or status["healthy"]:
        return None
    if status["state"] == "success":
        return {
            "reason": "stale",
            "age_hours": round(status["age_seconds"] / 3600, 1),
            "file": status["file"],
        }
    return {
        "reason": "last_run_failed" if status["state"] == "failed" else "state_unreadable",
        "finished_at": status.get("finished_at"),
        "error": status.get("error", ""),
    }


def sync_condition(now):
    """PRD: alert on two consecutive scheduled failures or over 26 hours without a success."""
    if not settings.ENABLE_CLOUD_SYNC:
        return None
    stale_after = timedelta(hours=settings.SYNC_STALE_HOURS)
    failing = []
    for account in CloudAccount.objects.filter(enabled=True).order_by("slug"):
        recent = list(account.runs.order_by("-created_at").values_list("status", flat=True)[:2])
        if len(recent) == 2 and all(item == "failed" for item in recent):
            failing.append({"account": account.slug, "reason": "two_consecutive_failures"})
        elif account.last_success_at is None:
            # Never succeeded: alert only once the connection has been enabled past the window, so
            # a fresh connection's first failed attempt does not page on its own.
            if now - account.created_at > stale_after:
                failing.append({"account": account.slug, "reason": "no_success_since_creation"})
        elif now - account.last_success_at > stale_after:
            failing.append(
                {
                    "account": account.slug,
                    "reason": "stale_success",
                    "last_success_at": account.last_success_at.isoformat(),
                }
            )
    return {"accounts": failing} if failing else None


def notify_condition(now):
    failed = NotificationTask.objects.filter(status="failed")
    count = failed.count()
    if not count:
        return None
    latest = failed.order_by("-created_at").values_list("created_at", flat=True).first()
    return {"failed_tasks": count, "latest_failed_at": latest.isoformat() if latest else None}


def audit_condition(now):
    if settings.AUDIT_SINK not in {"http", "syslog"}:
        return None
    stats = queue_stats(now)
    detail = {}
    if stats["failed"]:
        detail["failed"] = stats["failed"]
    oldest = stats["oldest_pending_seconds"]
    if oldest is not None and oldest > settings.AUDIT_LAG_ALERT_SECONDS:
        detail["oldest_pending_seconds"] = oldest
    return detail or None


def scan_condition(now):
    """The scan runs daily; no success for a full day plus grace means reminders stopped."""
    if not ReminderScan.objects.exists():
        return None
    latest = (
        ReminderScan.objects.filter(status="success")
        .order_by("-finished_at")
        .values_list("finished_at", flat=True)
        .first()
    )
    if latest is not None and now - latest <= timedelta(hours=settings.SCAN_STALE_HOURS):
        return None
    return {"last_success_at": latest.isoformat() if latest else None}


def run_checks(now=None):
    now = now or timezone.now()
    conditions = {
        "backup_stale": backup_condition(now),
        "sync_failing": sync_condition(now),
        "notify_failures": notify_condition(now),
        "audit_backlog": audit_condition(now),
        "scan_stale": scan_condition(now),
    }
    for key, detail in conditions.items():
        if detail is None:
            resolve(key, now)
        else:
            activate(key, detail, now)
    return sorted(key for key, detail in conditions.items() if detail is not None)


def locked_state(key):
    state = AlertState.objects.select_for_update().filter(key=key).first()
    if state is not None:
        return state
    try:
        with transaction.atomic():
            return AlertState.objects.create(key=key)
    except IntegrityError:
        return AlertState.objects.select_for_update().get(key=key)


def activate(key, detail, now):
    with transaction.atomic():
        state = locked_state(key)
        was_active = state.active
        state.active = True
        state.detail = detail
        if not was_active or state.since is None:
            state.since = now
        due = state.last_attempt_at is None or now - state.last_attempt_at >= timedelta(
            minutes=settings.ALERT_SILENCE_MINUTES
        )
        if due:
            state.last_attempt_at = now
        state.save()
    if not was_active:
        audit("alert.opened", key, changes={"detail": detail})
    if due:
        notify(key, state.since, detail, now)


def notify(key, since, detail, now):
    recipients = list(settings.ALERT_RECIPIENTS)
    if not recipients:
        audit(
            "alert.notify_failed",
            key,
            outcome="failed",
            changes={"error_code": "alert_recipients_unset"},
        )
        return
    label = ALERT_LABELS.get(key, key)
    subject = f"【域名管理系统】告警：{label}"
    body = "\n".join(
        [
            f"运行告警：{label}（{key}）",
            "开始时间：{}".format(timezone.localtime(since).strftime("%Y-%m-%d %H:%M:%S")),
            "当前时间：{}".format(timezone.localtime(now).strftime("%Y-%m-%d %H:%M:%S")),
            "",
            "条件详情：",
            json.dumps(detail, ensure_ascii=False, indent=2),
            "",
            (
                "请登录系统在“通知规则”页查看运行状态并处理；"
                f"在条件恢复前，本告警每 {settings.ALERT_SILENCE_MINUTES} 分钟提醒一次。"
            ),
        ]
    )
    error = send(recipients, subject, body)
    with transaction.atomic():
        state = AlertState.objects.select_for_update().get(pk=key)
        if error is None:
            state.last_sent_at, state.last_error_code = now, ""
        else:
            state.last_error_code = error
        state.save(update_fields=["last_sent_at", "last_error_code"])
    if error is None:
        audit("alert.notified", key, changes={"recipients": len(recipients)})
    else:
        audit("alert.notify_failed", key, outcome="failed", changes={"error_code": error})


def resolve(key, now):
    with transaction.atomic():
        state = AlertState.objects.select_for_update().filter(key=key).first()
        if state is None or not state.active:
            return
        was_notified = state.last_sent_at is not None
        state.active, state.detail = False, {}
        state.save(update_fields=["active", "detail"])
    audit("alert.resolved", key)
    recipients = list(settings.ALERT_RECIPIENTS)
    if not was_notified or not recipients:
        return
    label = ALERT_LABELS.get(key, key)
    error = send(
        recipients,
        f"【域名管理系统】告警恢复：{label}",
        "告警已恢复：{}（{}）。\n恢复时间：{}".format(
            label, key, timezone.localtime(now).strftime("%Y-%m-%d %H:%M:%S")
        ),
    )
    if error is not None:
        audit("alert.notify_failed", key, outcome="failed", changes={"error_code": error})
