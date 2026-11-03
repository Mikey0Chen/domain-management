from datetime import timedelta

from accounts.audit import record
from accounts.permissions import CanReadAssets, scoped_domains
from django.conf import settings
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import CloudAccount, DomainAsset
from .ownership import responsible_valid, with_responsibility
from .provider import ERROR_MESSAGES
from .service import enqueue


def can_manage_cloud(user):
    if not user or not user.is_authenticated:
        return False
    profile = user.securityprofile
    return profile.role == "system_admin" or (
        profile.role == "domain_admin" and profile.all_projects
    )


class CloudOperator(BasePermission):
    def has_permission(self, request, view):
        return can_manage_cloud(request.user)


class Query(serializers.Serializer):
    q = serializers.CharField(default="", max_length=100, allow_blank=True)
    risk = serializers.ChoiceField(
        choices=["all", "due", "expired", "unknown", "missing", "unassigned"], default="all"
    )
    page = serializers.IntegerField(default=1, min_value=1, max_value=10000)
    account = serializers.UUIDField(required=False)
    project = serializers.UUIDField(required=False)
    owner = serializers.IntegerField(required=False, min_value=1)
    tag = serializers.CharField(default="", allow_blank=True, max_length=32)


def asset_payload(item, duplicate=False):
    return {
        "id": item.pk,
        "name": item.name,
        "account": item.account.name,
        "provider": item.account.provider,
        "provider_label": item.account.get_provider_display(),
        # The same name registered under more than one connection is shown twice and flagged for
        # review rather than merged; a transfer in progress or a stale listing looks exactly so.
        "duplicate_name": duplicate,
        "project": item.project_scope.name,
        "owner": item.owner,
        "purpose": item.purpose,
        "project_id": str(item.project_scope_id),
        "responsible_user_id": item.responsible_user_id,
        "responsible_active": item.responsible_user.is_active if item.responsible_user_id else None,
        "responsible_valid": responsible_valid(item),
        "importance": item.importance,
        "tags": item.tags,
        "notes": item.notes,
        "business_version": item.business_version,
        "expires_on": item.expires_on,
        "registered_on": item.registered_on,
        "auto_renew": item.auto_renew,
        "domain_status": item.domain_status,
        "days_remaining": (item.expires_on - timezone.localdate()).days
        if item.expires_on
        else None,
        "last_seen_at": item.last_seen_at,
        "missing_since": item.missing_since,
        "stale": item.last_seen_at < timezone.now() - timedelta(hours=24),
    }


def filtered_assets(user, values):
    items = with_responsibility(
        scoped_domains(
            user, DomainAsset.objects.select_related("account", "project_scope", "responsible_user")
        )
    )
    if values.get("account"):
        items = items.filter(account_id=values["account"])
    if values.get("project"):
        items = items.filter(project_scope_id=values["project"])
    if values.get("owner"):
        items = items.filter(responsible_user_id=values["owner"])
    if values.get("tag"):
        items = items.filter(tags__contains=[values["tag"]])
    if values["q"]:
        items = items.filter(
            Q(name__icontains=values["q"])
            | Q(project_scope__name__icontains=values["q"])
            | Q(owner__icontains=values["q"])
        )
    today = timezone.localdate()
    counts = {
        "total": items.count(),
        "due": items.filter(expires_on__range=[today, today + timedelta(days=30)]).count(),
        "unknown": items.filter(expires_on__isnull=True).count(),
        "missing": items.filter(missing_since__isnull=False).count(),
    }
    if values["risk"] == "due":
        items = items.filter(expires_on__range=[today, today + timedelta(days=30)])
    elif values["risk"] == "expired":
        items = items.filter(expires_on__lt=today)
    elif values["risk"] == "unknown":
        items = items.filter(expires_on__isnull=True)
    elif values["risk"] == "missing":
        items = items.filter(missing_since__isnull=False)
    elif values["risk"] == "unassigned":
        items = items.filter(responsible_valid=False)
    return items, counts


def duplicate_names(user):
    """Names registered under more than one connection, within what the user may see."""
    scoped = scoped_domains(user, DomainAsset.objects.all())
    return set(
        scoped.values("name").annotate(n=Count("id")).filter(n__gt=1).values_list("name", flat=True)
    )


class AssetsView(APIView):
    permission_classes = [CanReadAssets]

    def get(self, request):
        values = Query(data=request.query_params)
        values.is_valid(raise_exception=True)
        values = values.validated_data
        items, counts = filtered_assets(request.user, values)
        duplicates = duplicate_names(request.user)
        offset = (values["page"] - 1) * 20
        data = {
            "source": "cloud",
            "count": items.count(),
            "page": values["page"],
            "overview": counts,
            "results": [
                asset_payload(item, item.name in duplicates) for item in items[offset : offset + 20]
            ],
        }
        record(request, "cloud.assets.list", object_type="domain_asset")
        return Response(data)


class AssetView(APIView):
    permission_classes = [CanReadAssets]

    def get(self, request, pk):
        item = get_object_or_404(
            scoped_domains(
                request.user, DomainAsset.objects.select_related("account", "project_scope")
            ),
            pk=pk,
        )
        data = asset_payload(item, item.name in duplicate_names(request.user))
        record(request, "cloud.assets.detail", object_type="domain_asset", object_id=pk)
        return Response({"result": data, "source": "cloud"})


def run_payload(run):
    return {
        "id": run.pk,
        "status": run.status,
        "created_at": run.created_at,
        "finished_at": run.finished_at,
        "pages": run.pages,
        "items": run.items,
        "error": ERROR_MESSAGES.get(run.error_code, ""),
        "request_ids": run.request_ids,
    }


class AccountsView(APIView):
    permission_classes = [CloudOperator]

    def get(self, request):
        result = []
        for account in CloudAccount.objects.select_related("default_project").all()[:100]:
            latest = account.runs.first()
            result.append(
                {
                    "id": account.pk,
                    "name": account.name,
                    "provider": account.provider,
                    "provider_label": account.get_provider_display(),
                    "enabled": account.enabled,
                    "default_project": account.default_project.name,
                    "last_success_at": account.last_success_at,
                    "stale": not account.last_success_at
                    or account.last_success_at < timezone.now() - timedelta(hours=24),
                    "latest_run": run_payload(latest) if latest else None,
                }
            )
        record(request, "cloud.accounts.list", object_type="cloud_account")
        return Response({"results": result, "sync_enabled": settings.ENABLE_CLOUD_SYNC})


class RunsView(APIView):
    permission_classes = [CloudOperator]

    def get(self, request, pk):
        account = get_object_or_404(CloudAccount, pk=pk)
        result = [run_payload(run) for run in account.runs.all()[:20]]
        record(request, "cloud.runs.list", object_type="cloud_account", object_id=pk)
        return Response({"results": result})

    def post(self, request, pk):
        get_object_or_404(CloudAccount, pk=pk)
        if request.data:
            raise serializers.ValidationError("同步接口不接收凭据或其他参数。")
        run = enqueue(pk, request)
        return Response(run_payload(run), status=202)
