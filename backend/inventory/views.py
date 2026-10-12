from datetime import timedelta

from accounts.audit import record
from accounts.permissions import CanReadAssets, scoped_domains
from django.conf import settings
from django.db import connection
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.decorators.http import require_safe
from rest_framework.exceptions import NotFound
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import DemoDomain, ServiceHeartbeat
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
        if not settings.ENABLE_DEMO or settings.APP_ENV not in {"development", "test"}:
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
