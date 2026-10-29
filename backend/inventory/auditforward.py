"""Central audit forwarding: a durable queue row per event plus paced delivery attempts.

While ``AUDIT_SINK`` names a sink, every audit event gets a forwarding row in the same
transaction, so a business write cannot commit without a durable forwarding record. Delivery
is at-least-once; the event id travels with the payload and the sink is expected to
de-duplicate. A successful delivery writes no audit event of its own (that would loop);
retries and failures are audited, and those records forward like any other event.
"""

import contextlib
import datetime
import http.client
import json
import os
import socket
import ssl
import stat
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import AuditEvent, AuditForward

WORKER = "audit_worker"
SINK_NAMES = {"http", "syslog"}
BACKOFF_MINUTES = [1, 5, 15, 60, 240]
MAX_ATTEMPTS = len(BACKOFF_MINUTES)
TASK_LEASE = timedelta(minutes=2)
HTTP_TIMEOUT_SECONDS = 10
SYSLOG_TIMEOUT_SECONDS = 10
MAX_CREDENTIAL_BYTES = 4096
RETRYABLE_HTTP_STATUSES = {408, 425, 429}
# A rejected payload or an unknown sink name will not succeed on retry; everything else
# (network, TLS, credentials, configuration) is retried with backoff before parking.
PERMANENT_ERRORS = {"sink_rejected", "sink_invalid"}
DELIVERY_ERRORS = {
    "sink_unconfigured": "转存目标未配置",
    "sink_invalid": "转存类型不受支持",
    "sink_credentials_invalid": "转存凭据文件无效",
    "sink_url_invalid": "转存地址无效（仅接受 https）",
    "sink_unreachable": "转存目标不可达",
    "sink_tls_failed": "转存目标 TLS 校验失败",
    "sink_rejected": "转存目标拒绝该事件",
    "worker_interrupted": "发送进程中断",
    "internal_error": "内部错误",
}


def sink_name():
    return str(settings.AUDIT_SINK or "none").strip().lower()


def on_audit_event_saved(sender, instance, created, **kwargs):
    """post_save receiver: queue every new audit event while a sink is configured."""
    if created:
        enqueue(instance)


def enqueue(event):
    name = sink_name()
    if name not in SINK_NAMES:
        return None
    return AuditForward.objects.create(event=event, sink=name)


def payload(event):
    """The wire format. Stable field names; the sink de-duplicates by event_id."""
    return {
        "event_id": str(event.id),
        "occurred_at": event.occurred_at.isoformat(),
        "request_id": str(event.request_id) if event.request_id else None,
        "actor": event.actor,
        "role": event.role,
        "source_ip": event.source_ip,
        "action": event.action,
        "object_type": event.object_type,
        "object_id": event.object_id,
        "outcome": event.outcome,
        "changes": event.changes,
    }


def payload_bytes(event):
    return json.dumps(
        payload(event), ensure_ascii=False, separators=(",", ":"), sort_keys=True
    ).encode("utf-8")


def audit(action, object_id, outcome="success", changes=None):
    AuditEvent.objects.create(
        actor=WORKER,
        action=action,
        object_type="audit_forward",
        object_id=str(object_id),
        outcome=outcome,
        changes=changes or {},
    )


def read_credentials():
    """Optional bearer token for the HTTP sink; problems return an error code, never raise."""
    path = Path(settings.AUDIT_CREDENTIALS_DIR) / "sink.json"
    try:
        info = os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        return None, None
    except OSError:
        return None, "sink_credentials_invalid"
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_CREDENTIAL_BYTES:
        return None, "sink_credentials_invalid"
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor) as handle:
            data = json.load(handle)
        if not isinstance(data, dict) or set(data) != {"token"}:
            raise ValueError
        token = data["token"]
        if (
            not isinstance(token, str)
            or not 1 <= len(token) <= 512
            or any(c.isspace() for c in token)
        ):
            raise ValueError
        return token, None
    except (OSError, ValueError, UnicodeError):
        return None, "sink_credentials_invalid"


def deliver_http(event):
    """POST the event to the configured sink. https only, and redirects are never followed."""
    url = str(settings.AUDIT_SINK_URL or "").strip()
    if not url:
        return "sink_unconfigured"
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname:
        return "sink_url_invalid"
    token, error = read_credentials()
    if error:
        return error
    headers = {
        "Content-Type": "application/json",
        "X-Audit-Event-Id": str(event.id),
    }
    if token:
        headers["Authorization"] = "Bearer " + token
    path = parsed.path or "/"
    if parsed.query:
        path = path + "?" + parsed.query
    connection = http.client.HTTPSConnection(
        parsed.hostname,
        parsed.port or 443,
        timeout=HTTP_TIMEOUT_SECONDS,
        context=ssl.create_default_context(),
    )
    try:
        connection.request("POST", path, body=payload_bytes(event), headers=headers)
        response = connection.getresponse()
        response.read()
        status = response.status
    except ssl.SSLError:
        return "sink_tls_failed"
    except (TimeoutError, OSError, http.client.HTTPException):
        return "sink_unreachable"
    except Exception:
        return "internal_error"
    finally:
        with contextlib.suppress(Exception):
            connection.close()
    if 200 <= status < 300:
        return None
    if status in RETRYABLE_HTTP_STATUSES or status >= 500:
        return "sink_unreachable"
    return "sink_rejected"


def syslog_frame(event):
    """RFC 5424 frame, newline-delimited (RFC 6587 non-transparent framing).

    Facility 13 (log audit), severity 6 (informational); the JSON payload is the message.
    """
    occurred = event.occurred_at.astimezone(datetime.UTC)
    timestamp = occurred.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    priority = 13 * 8 + 6
    header = "<{}>1 {} {} {} - - - ".format(priority, timestamp, "domain-management", "audit")
    return header.encode("ascii") + payload_bytes(event) + b"\n"


def deliver_syslog(event):
    address = str(settings.AUDIT_SINK_ADDRESS or "").strip()
    if not address:
        return "sink_unconfigured"
    host, _, port = address.rpartition(":")
    try:
        with socket.create_connection(
            (host, int(port)), timeout=SYSLOG_TIMEOUT_SECONDS
        ) as connection:
            connection.sendall(syslog_frame(event))
    except (TimeoutError, OSError):
        return "sink_unreachable"
    except Exception:
        return "internal_error"
    return None


def deliver(forward):
    """One delivery attempt; returns None on success or a stable error code."""
    if forward.sink == "http":
        return deliver_http(forward.event)
    if forward.sink == "syslog":
        return deliver_syslog(forward.event)
    return "sink_invalid"


def claim(now):
    with transaction.atomic():
        # Deliberately no select_related: PostgreSQL takes the FOR UPDATE lock on every table in
        # the join, and the audit table has UPDATE revoked by design (append-only), so locking it
        # would fail with "permission denied". The audit row is immutable and never needs a lock.
        forward = (
            AuditForward.objects.select_for_update(skip_locked=True)
            .filter(
                Q(status="pending", next_attempt_at__lte=now)
                | Q(status="sending", lease_until__lte=now)
            )
            .order_by("created_at", "id")
            .first()
        )
        if forward is None:
            return None
        if forward.status == "sending":
            # The attempt's outcome is unknown. At-least-once delivery with sink-side
            # de-duplication means a retry is safe, so requeue instead of parking the row.
            requeue(forward, "worker_interrupted", now)
            return None
        forward.status, forward.lease_until = "sending", now + TASK_LEASE
        forward.save(update_fields=["status", "lease_until"])
        return forward


def requeue(forward, error_code, now):
    forward.attempts += 1
    forward.last_error_code, forward.lease_until = error_code, None
    if error_code in PERMANENT_ERRORS or forward.attempts >= MAX_ATTEMPTS:
        forward.status = "failed"
        action = "audit.forward_failed"
    else:
        forward.status = "pending"
        forward.next_attempt_at = now + timedelta(minutes=BACKOFF_MINUTES[forward.attempts - 1])
        action = "audit.forward_retry_scheduled"
    forward.save(
        update_fields=["status", "attempts", "last_error_code", "next_attempt_at", "lease_until"]
    )
    audit(
        action,
        forward.pk,
        outcome="failed",
        changes={
            "error_code": error_code,
            "attempts": forward.attempts,
            "event_id": str(forward.event_id),
        },
    )


def record_outcome(forward_id, error_code, now):
    with transaction.atomic():
        forward = AuditForward.objects.select_for_update().get(pk=forward_id)
        if forward.status != "sending":
            return
        if error_code is None:
            forward.status, forward.delivered_at, forward.last_error_code = "sent", now, ""
            forward.lease_until = None
            forward.save(update_fields=["status", "delivered_at", "last_error_code", "lease_until"])
            # Deliberately no audit event here: a successful forward is its own evidence and
            # auditing it would enqueue a new event for every delivered event, without end.
            return
        requeue(forward, error_code, now)


def deliver_next(now=None):
    """Claim and attempt one delivery. Returns True when a row was processed."""
    now = now or timezone.now()
    forward = claim(now)
    if forward is None:
        return False
    error_code = deliver(forward)
    record_outcome(forward.pk, error_code, timezone.now())
    return True


def deliver_pending(limit=20):
    """Worker entry point. Without a configured sink nothing is attempted and rows stay queued."""
    if sink_name() not in SINK_NAMES:
        return 0
    processed = 0
    while processed < limit and deliver_next():
        processed += 1
    return processed


def queue_stats(now=None):
    now = now or timezone.now()
    oldest = (
        AuditForward.objects.filter(status__in=["pending", "sending"])
        .order_by("created_at")
        .values_list("created_at", flat=True)
        .first()
    )
    return {
        "pending": AuditForward.objects.filter(status__in=["pending", "sending"]).count(),
        "failed": AuditForward.objects.filter(status="failed").count(),
        "oldest_pending_seconds": int((now - oldest).total_seconds()) if oldest else None,
        "last_delivered_at": AuditForward.objects.filter(status="sent")
        .order_by("-delivered_at")
        .values_list("delivered_at", flat=True)
        .first(),
    }
