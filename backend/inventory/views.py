from datetime import timedelta

from accounts.audit import record
from accounts.permissions import CanReadAssets, scoped_domains
from cloudsync.models import CloudAccount
from cloudsync.views import CloudOperator
from config.features import demo_available
from django.conf import settings
from django.db import connection
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.decorators.http import require_safe
from reminders.channel import ERROR_MESSAGES
from reminders.models import NotificationTask
from rest_framework.exceptions import NotFound
from rest_framework.response import Response
from rest_framework.views import APIView

from . import auditforward, monitoring
from .models import AlertState, DemoDomain, ServiceHeartbeat
from .serializers import DemoDomainSerializer, DomainQuery


@require_safe
def live(request):
    return JsonResponse({"status": "ok"})


@require_safe
def ready(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        # A reachable database is not ready until migrations have been applied.
        ServiceHeartbeat.objects.exists()
        return JsonResponse({"status": "ready"})
    except Exception:
        return JsonResponse({"status": "unavailable"}, status=503)


class DemoOnlyView(APIView):
    permission_classes = [CanReadAssets]
    http_method_names = ["get", "head", "options"]

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if not demo_available():
            raise NotFound()

    def record_access(self, request, action, object_id=""):
        # Failure to persist this event fails the read request as well.
        record(request, action, object_type="demo_domain", object_id=object_id)


class DemoDomains(DemoOnlyView):
    def get(self, request):
        query = DomainQuery(data=request.query_params)
        query.is_valid(raise_exception=True)
        data = query.validated_data
        today = timezone.localdate()
        items = scoped_domains(request.user, DemoDomain.objects.all())
        if data["q"]:
            items = items.filter(
                Q(name__icontains=data["q"])
                | Q(project__icontains=data["q"])
                | Q(owner__icontains=data["q"])
            )
        if data["risk"] == "due":
            items = items.filter(expires_on__gte=today, expires_on__lte=today + timedelta(days=30))
        elif data["risk"] == "unassigned":
            items = items.filter(owner="")
        elif data["risk"] == "expired":
            items = items.filter(expires_on__lt=today)
        count = items.count()
        offset = (data["page"] - 1) * 20
        results = DemoDomainSerializer(items[offset : offset + 20], many=True).data
        self.record_access(request, "demo.domains.list")
        return Response(
            {"source": "demo", "count": count, "page": data["page"], "results": results}
        )


class DemoDomainDetail(DemoOnlyView):
    def get(self, request, pk):
        item = get_object_or_404(scoped_domains(request.user, DemoDomain.objects.all()), pk=pk)
        data = DemoDomainSerializer(item).data
        self.record_access(request, "demo.domains.detail", str(pk))
        return Response({"source": "demo", "result": data})


class DemoOverview(DemoOnlyView):
    def get(self, request):
        today = timezone.localdate()
        items = scoped_domains(request.user, DemoDomain.objects.all())
        heartbeat = ServiceHeartbeat.objects.filter(name="worker").first()
        data = {
            "source": "demo",
            "total": items.count(),
            "due": items.filter(
                expires_on__gte=today, expires_on__lte=today + timedelta(days=30)
            ).count(),
            "expired": items.filter(expires_on__lt=today).count(),
            "unassigned": items.filter(owner="").count(),
            "as_of": timezone.now().isoformat(),
            "worker_available": bool(
                heartbeat and heartbeat.last_seen >= timezone.now() - timedelta(seconds=45)
            ),
        }
        self.record_access(request, "demo.overview.read")
        return Response(data)


OPS_ERROR_MESSAGES = dict(ERROR_MESSAGES)
OPS_ERROR_MESSAGES["alert_recipients_unset"] = "未配置告警值守收件人，告警未发送。"


class OpsStatus(APIView):
    """Deployment-level runtime status for cloud operators: release, backup, audit, alerts."""

    permission_classes = [CloudOperator]

    def get(self, request):
        now = timezone.now()
        heartbeat = ServiceHeartbeat.objects.filter(name="worker").first()
        audit = auditforward.queue_stats(now)
        audit["sink"] = settings.AUDIT_SINK
        alerts = [
            {
                "key": state.key,
                "label": monitoring.ALERT_LABELS.get(state.key, state.key),
                "active": state.active,
                "since": state.since,
                "last_sent_at": state.last_sent_at,
                "last_attempt_at": state.last_attempt_at,
                "last_error": OPS_ERROR_MESSAGES.get(state.last_error_code, ""),
                "detail": state.detail,
            }
            for state in AlertState.objects.order_by("key")
        ]
        notify_counts = {
            key: NotificationTask.objects.filter(status=key).count()
            for key in ("queued", "sending", "failed")
        }
        record(request, "ops.status.read", object_type="service_heartbeat", object_id="worker")
        return Response(
            {
                "release": {
                    "version": settings.RELEASE_VERSION,
                    "commit": settings.RELEASE_COMMIT,
                },
                "worker": {
                    "last_seen": heartbeat.last_seen if heartbeat else None,
                    "available": bool(
                        heartbeat and heartbeat.last_seen >= now - timedelta(seconds=45)
                    ),
                },
                "backup": monitoring.backup_status(now),
                "audit": audit,
                "alerts": alerts,
                "notify": notify_counts,
                "sync": {
                    "enabled": settings.ENABLE_CLOUD_SYNC,
                    "accounts": [
                        {
                            "slug": account.slug,
                            "provider": account.provider,
                            "provider_label": account.get_provider_display(),
                            "enabled": account.enabled,
                            "last_success_at": account.last_success_at,
                        }
                        for account in CloudAccount.objects.order_by("slug")
                    ],
                },
            }
        )
