"""To-do list for asset roles and notification administration for cloud operators."""

from datetime import timedelta

from accounts.audit import record
from accounts.permissions import CanReadAssets, require_recent_auth, scoped_domains
from cloudsync.business import Conflict, StrictInput, check_role, lock_actor, values
from cloudsync.models import ACTIVE_RENEWAL_STATUSES, DomainAsset
from cloudsync.ownership import responsible_valid
from cloudsync.views import CloudOperator
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import Throttled
from rest_framework.response import Response
from rest_framework.views import APIView

from .channel import ERROR_MESSAGES
from .content import render_test
from .models import (
    ChannelStatus,
    ExpiryReminder,
    NotificationTask,
    ReminderEvent,
    ReminderRule,
    ReminderScan,
)

SCAN_ERRORS = {
    "worker_interrupted": "扫描进程中断，将重新安排。",
    "internal_error": "扫描暂时失败，请按任务编号联系管理员。",
}
RULE_FIELDS = [
    "levels",
    "digest_within_days",
    "escalation_workdays",
    "scan_time",
    "include_domain_names",
    "login_url",
    "admin_recipients",
]


def scoped_reminders(user):
    return ExpiryReminder.objects.filter(
        asset_id__in=scoped_domains(user, DomainAsset.objects.all()).values("pk")
    )


def reminder_payload(item, detail=False):
    asset = item.asset
    renewal = asset.renewals.filter(status__in=ACTIVE_RENEWAL_STATUSES).first()
    today = timezone.localdate()
    result = {
        "id": item.pk,
        "asset_id": asset.pk,
        "domain": asset.name,
        "project": asset.project_scope.name,
        "owner": asset.responsible_user.username if asset.responsible_user_id else "",
        "responsible_valid": responsible_valid(asset),
        "expires_on": asset.expires_on,
        "cycle_expires_on": item.cycle_expires_on,
        "days_remaining": (asset.expires_on - today).days if asset.expires_on else None,
        "level_days": item.current_level_days,
        "status": item.status,
        "status_label": item.get_status_display(),
        "opened_at": item.opened_at,
        "escalated_at": item.escalated_at,
        "acknowledged_at": item.acknowledged_at,
        "acknowledged_by": item.acknowledged_by,
        "closed_at": item.closed_at,
        "close_reason": item.close_reason,
        "version": item.version,
        "stale": asset.last_seen_at < timezone.now() - timedelta(hours=24),
        "missing": asset.missing_since is not None,
        "renewal_status": renewal.status if renewal else None,
        "renewal_id": renewal.pk if renewal else None,
    }
    if detail:
        result["events"] = list(
            item.events.values(
                "kind", "level_days", "audience", "backfilled", "actor", "note", "occurred_at"
            )
        )
    return result


def overview(items, rule):
    today = timezone.localdate()
    active = items.exclude(status="closed")
    return {
        "open": active.filter(status="open").count(),
        "acknowledged": active.filter(status="acknowledged").count(),
        "escalated": active.filter(escalated_at__isnull=False).count(),
        "within_digest": active.filter(
            asset__expires_on__range=[today, today + timedelta(days=rule.digest_within_days)]
        ).count(),
        "expired": active.filter(asset__expires_on__lt=today).count(),
        "in_renewal": active.filter(asset__renewals__status__in=ACTIVE_RENEWAL_STATUSES)
        .distinct()
        .count(),
    }


class ListQuery(serializers.Serializer):
    status = serializers.ChoiceField(
        choices=["active", "open", "acknowledged", "closed", "all"], default="active"
    )
    page = serializers.IntegerField(default=1, min_value=1, max_value=10000)
    q = serializers.CharField(default="", allow_blank=True, max_length=100)


class RemindersView(APIView):
    permission_classes = [CanReadAssets]

    def get(self, request):
        data = values(ListQuery, request.query_params)
        rule = ReminderRule.current()
        items = scoped_reminders(request.user).select_related(
            "asset__project_scope", "asset__responsible_user"
        )
        summary = overview(items, rule)
        if data["status"] == "active":
            items = items.exclude(status="closed")
        elif data["status"] != "all":
            items = items.filter(status=data["status"])
        if data["q"]:
            items = items.filter(
                Q(asset__name__icontains=data["q"])
                | Q(asset__project_scope__name__icontains=data["q"])
                | Q(asset__owner__icontains=data["q"])
            )
        items = items.order_by("asset__expires_on", "asset__name", "id")
        offset = (data["page"] - 1) * 20
        result = {
            "count": items.count(),
            "page": data["page"],
            "overview": summary,
            "digest_within_days": rule.digest_within_days,
            "results": [reminder_payload(item) for item in items[offset : offset + 20]],
        }
        record(request, "reminder.list", object_type="expiry_reminder")
        return Response(result)


class Acknowledgement(StrictInput):
    action = serializers.ChoiceField(choices=["acknowledge"])
    version = serializers.IntegerField(min_value=1)
    note = serializers.CharField(max_length=1000)


class ReminderView(APIView):
    permission_classes = [CanReadAssets]

    def get(self, request, pk):
        item = get_object_or_404(
            scoped_reminders(request.user).select_related(
                "asset__project_scope", "asset__responsible_user"
            ),
            pk=pk,
        )
        result = reminder_payload(item, True)
        record(request, "reminder.detail", object_type="expiry_reminder", object_id=pk)
        return Response({"result": result})

    def post(self, request, pk):
        data = values(Acknowledgement, request.data)
        check_role(request, {"domain_admin", "owner"})
        with transaction.atomic():
            lock_actor(request)
            candidate = get_object_or_404(scoped_reminders(request.user), pk=pk)
            # Consistent lock order with business edits and sync: asset -> reminder.
            DomainAsset.objects.select_for_update().get(pk=candidate.asset_id)
            item = get_object_or_404(
                ExpiryReminder.objects.select_for_update().filter(
                    pk__in=scoped_reminders(request.user).values("pk")
                ),
                pk=pk,
            )
            if data["version"] != item.version:
                raise Conflict()
            if item.status == "closed":
                raise Conflict("该事项已关闭，无需确认。")
            before = item.status
            item.status, item.acknowledged_at = "acknowledged", timezone.now()
            item.acknowledged_by = request.user.username
            item.version += 1
            item.save(update_fields=["status", "acknowledged_at", "acknowledged_by", "version"])
            ReminderEvent.objects.create(
                reminder=item, kind="acknowledged", actor=request.user.username, note=data["note"]
            )
            record(
                request,
                "reminder.acknowledged",
                object_type="expiry_reminder",
                object_id=pk,
                changes={"before": before, "note": data["note"], "version": item.version},
            )
            return Response({"result": reminder_payload(item, True)})


def rule_payload(rule):
    return {
        "levels": rule.levels,
        "digest_within_days": rule.digest_within_days,
        "escalation_workdays": rule.escalation_workdays,
        "scan_time": rule.scan_time.strftime("%H:%M"),
        "include_domain_names": rule.include_domain_names,
        "login_url": rule.login_url,
        "admin_recipients": rule.admin_recipients,
        "version": rule.version,
        "updated_at": rule.updated_at,
        "updated_by": rule.updated_by,
    }


class RulesInput(StrictInput):
    version = serializers.IntegerField(min_value=1)
    levels = serializers.ListField(
        child=serializers.IntegerField(min_value=1, max_value=365),
        allow_empty=False,
        max_length=8,
    )
    digest_within_days = serializers.IntegerField(min_value=1, max_value=90)
    escalation_workdays = serializers.IntegerField(min_value=1, max_value=30)
    scan_time = serializers.TimeField(format="%H:%M", input_formats=["%H:%M", "%H:%M:%S"])
    include_domain_names = serializers.BooleanField()
    login_url = serializers.CharField(max_length=200, allow_blank=True)
    admin_recipients = serializers.ListField(child=serializers.EmailField(), max_length=20)

    def validate_levels(self, value):
        if len(set(value)) != len(value):
            raise serializers.ValidationError("提醒级别天数不能重复。")
        return sorted(value, reverse=True)

    def validate_login_url(self, value):
        if not value:
            return value
        host = value[len("https://") :].split("/", 1)[0] if value.startswith("https://") else ""
        if not host or "@" in host or any(character.isspace() for character in value):
            raise serializers.ValidationError("登录链接需为 https 地址，且不包含账号信息。")
        return value

    def validate_admin_recipients(self, value):
        return list(dict.fromkeys(item.strip() for item in value))


class RulesView(APIView):
    permission_classes = [CloudOperator]

    def get(self, request):
        rule = ReminderRule.current()
        record(request, "notify.rules.read", object_type="reminder_rule", object_id=1)
        return Response({"result": rule_payload(rule)})

    def patch(self, request):
        require_recent_auth(request)
        data = values(RulesInput, request.data)
        with transaction.atomic():
            lock_actor(request)
            ReminderRule.current()
            rule = ReminderRule.objects.select_for_update().get(pk=1)
            if data["version"] != rule.version:
                raise Conflict()
            before = {k: v for k, v in rule_payload(rule).items() if k != "updated_at"}
            for field in RULE_FIELDS:
                setattr(rule, field, data[field])
            rule.version += 1
            rule.updated_by = request.user.username
            rule.save()
            after = {k: v for k, v in rule_payload(rule).items() if k != "updated_at"}
            record(
                request,
                "notify.rules_updated",
                object_type="reminder_rule",
                object_id=1,
                changes={"before": before, "after": after},
            )
            return Response({"result": rule_payload(rule)})


def scan_payload(scan):
    return {
        "id": scan.pk,
        "scan_date": scan.scan_date,
        "status": scan.status,
        "status_label": scan.get_status_display(),
        "requested_by": scan.requested_by,
        "created_at": scan.created_at,
        "started_at": scan.started_at,
        "finished_at": scan.finished_at,
        "stats": scan.stats,
        "error": SCAN_ERRORS.get(scan.error_code, ""),
    }


def task_payload(task):
    return {
        "id": task.pk,
        "kind": task.kind,
        "kind_label": task.get_kind_display(),
        "status": task.status,
        "status_label": task.get_status_display(),
        "subject": task.subject,
        "recipient_count": len(task.recipients),
        "attempts": task.attempts,
        "error": ERROR_MESSAGES.get(task.last_error_code, ""),
        "next_attempt_at": task.next_attempt_at,
        "sent_at": task.sent_at,
        "created_at": task.created_at,
        "requested_by": task.requested_by,
    }


class NotifyStatusView(APIView):
    permission_classes = [CloudOperator]

    def get(self, request):
        status = ChannelStatus.objects.filter(name="smtp").first()
        latest = ReminderScan.objects.first()
        counts = {
            key: NotificationTask.objects.filter(status=key).count()
            for key in ("queued", "sending", "sent", "failed", "suppressed")
        }
        result = {
            "enabled": settings.ENABLE_NOTIFICATIONS,
            "channel": {
                "name": "smtp",
                "configured": bool(status and status.configured),
                "checked_at": status.checked_at if status else None,
                "last_success_at": status.last_success_at if status else None,
                "last_failure_at": status.last_failure_at if status else None,
                "last_error": ERROR_MESSAGES.get(status.last_error_code, "") if status else "",
                "consecutive_failures": status.consecutive_failures if status else 0,
            },
            "last_scan": scan_payload(latest) if latest else None,
            "counts": counts,
            "tasks": [task_payload(task) for task in NotificationTask.objects.all()[:20]],
        }
        record(request, "notify.status.read", object_type="notification_task")
        return Response(result)


def reject_payload(request, message):
    if request.data:
        raise serializers.ValidationError(message)


class ScanRequestView(APIView):
    permission_classes = [CloudOperator]

    def post(self, request):
        reject_payload(request, "扫描接口不接收参数。")
        now = timezone.now()
        with transaction.atomic():
            active = (
                ReminderScan.objects.select_for_update()
                .filter(status__in=["queued", "running"])
                .first()
            )
            if active:
                return Response({"result": scan_payload(active)}, status=202)
            latest = ReminderScan.objects.first()
            if latest and latest.created_at > now - timedelta(seconds=60):
                raise Throttled(wait=60, detail="请至少间隔 60 秒再提交扫描。")
            scan = ReminderScan.objects.create(
                scan_date=timezone.localtime(now).date(), requested_by=request.user.username
            )
            record(request, "notify.scan_requested", object_type="reminder_scan", object_id=scan.pk)
        return Response({"result": scan_payload(scan)}, status=202)


class TestMessageView(APIView):
    permission_classes = [CloudOperator]

    def post(self, request):
        reject_payload(request, "测试邮件接口不接收参数。")
        now = timezone.now()
        rule = ReminderRule.current()
        if not rule.admin_recipients:
            raise serializers.ValidationError("请先在通知规则中配置管理员收件人。")
        with transaction.atomic():
            latest = NotificationTask.objects.filter(kind="test").first()
            if latest and latest.created_at > now - timedelta(seconds=60):
                raise Throttled(wait=60, detail="请至少间隔 60 秒再发送测试邮件。")
            task = NotificationTask.objects.create(
                kind="test",
                recipients=list(rule.admin_recipients),
                subject="【域名管理】通知渠道测试",
                body=render_test(rule),
                status="queued" if settings.ENABLE_NOTIFICATIONS else "suppressed",
                requested_by=request.user.username,
            )
            record(
                request,
                "notify.test_requested",
                object_type="notification_task",
                object_id=task.pk,
                changes={"status": task.status, "recipients": len(task.recipients)},
            )
        return Response({"result": task_payload(task)}, status=202)


class TaskRetryView(APIView):
    permission_classes = [CloudOperator]

    def post(self, request, pk):
        reject_payload(request, "重试接口不接收参数。")
        with transaction.atomic():
            task = get_object_or_404(NotificationTask.objects.select_for_update(), pk=pk)
            if task.status != "failed":
                raise Conflict("只有发送失败的邮件可以重试。")
            task.status, task.attempts, task.last_error_code = "queued", 0, ""
            task.next_attempt_at = timezone.now()
            task.save(update_fields=["status", "attempts", "last_error_code", "next_attempt_at"])
            record(request, "notify.retry_requested", object_type="notification_task", object_id=pk)
        return Response({"result": task_payload(task)})
