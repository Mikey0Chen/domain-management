"""Project-scoped business edits; never issues cloud mutations."""

import csv
import io

from accounts.audit import record
from accounts.models import SecurityProfile
from accounts.permissions import CanReadAssets, scoped_domains
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404
from inventory.models import Project
from rest_framework import serializers
from rest_framework.exceptions import APIException, PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import ACTIVE_RENEWAL_STATUSES, DomainAsset
from .ownership import eligible_owners
from .views import Query, asset_payload, filtered_assets


class Conflict(APIException):
    status_code = 409
    default_detail = "记录已变化，请刷新后重新操作。"


class StrictInput(serializers.Serializer):
    def to_internal_value(self, data):
        if not isinstance(data, dict) or set(data) - set(self.fields):
            raise serializers.ValidationError({"non_field_errors": ["请求包含不支持的字段。"]})
        return super().to_internal_value(data)


def values(schema, data):
    result = schema(data=data)
    result.is_valid(raise_exception=True)
    return result.validated_data


def projects_for(user):
    profile = user.securityprofile
    if profile.role == "domain_admin" and profile.all_projects:
        return Project.objects.all()
    return Project.objects.filter(grants__user=user)


def check_role(request, roles):
    if request.user.securityprofile.role not in roles:
        raise PermissionDenied("当前角色不能执行此操作。")


def lock_actor(request):
    # Match account changes: User -> profile. NO KEY UPDATE permits unrelated FK checks.
    user = get_user_model().objects.select_for_update(no_key=True).get(pk=request.user.pk)
    profile = SecurityProfile.objects.select_for_update().get(user=user)
    if not user.is_active or profile.auth_version != request.session.get("auth_version"):
        raise PermissionDenied("授权已变化，请重新登录。")
    user.securityprofile = profile
    request.user = user


class BusinessInput(StrictInput):
    version = serializers.IntegerField(min_value=1)
    project_id = serializers.UUIDField(required=False)
    responsible_user_id = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    purpose = serializers.CharField(required=False, allow_blank=True, max_length=240)
    importance = serializers.ChoiceField(required=False, choices=["critical", "normal", "reserve"])
    tags = serializers.ListField(
        required=False, max_length=10, child=serializers.CharField(max_length=32)
    )
    notes = serializers.CharField(required=False, allow_blank=True, max_length=2000)

    def validate(self, data):
        if len(data) < 2:
            raise serializers.ValidationError("至少指定一个业务字段。")
        if "tags" in data:
            data["tags"] = list(dict.fromkeys(data["tags"]))
        return data


def apply_business(request, pk, data):
    check_role(request, {"domain_admin", "owner"})
    item = get_object_or_404(
        DomainAsset.objects.select_for_update().filter(
            pk__in=scoped_domains(request.user, DomainAsset.objects.all()).values("pk")
        ),
        pk=pk,
    )
    if data["version"] != item.business_version:
        raise Conflict()
    if request.user.securityprofile.role == "owner" and set(data) - {"version", "purpose", "notes"}:
        raise PermissionDenied("业务负责人仅可维护授权项目内的用途和备注。")
    before = asset_payload(item)
    project_id = data.get("project_id", item.project_scope_id)
    if not projects_for(request.user).filter(pk=project_id).exists():
        raise PermissionDenied("目标项目不在授权范围内。")
    if (
        project_id != item.project_scope_id
        and item.renewals.filter(status__in=ACTIVE_RENEWAL_STATUSES).exists()
    ):
        raise Conflict("存在未结束的续费流程，请先处理后再调整项目。")
    owner_id = data.get("responsible_user_id", item.responsible_user_id)
    if owner_id is not None and (
        "responsible_user_id" in data or project_id != item.project_scope_id
    ):
        allowed = eligible_owners(project_id).filter(pk=owner_id).exists()
        if not allowed:
            raise serializers.ValidationError("负责人需为目标项目内有效的业务负责人或域名管理员。")
    item.project_scope_id = project_id
    if "responsible_user_id" in data:
        item.responsible_user_id = owner_id
        item.owner = "" if owner_id is None else get_user_model().objects.get(pk=owner_id).username
    for field in ("purpose", "importance", "tags", "notes"):
        if field in data:
            setattr(item, field, data[field])
    item.business_version += 1
    item.save(
        update_fields=[
            "project_scope",
            "responsible_user",
            "owner",
            "purpose",
            "importance",
            "tags",
            "notes",
            "business_version",
            "updated_at",
        ]
    )
    after = asset_payload(item)
    fields = [
        "project_id",
        "responsible_user_id",
        "owner",
        "purpose",
        "importance",
        "tags",
        "notes",
        "business_version",
    ]
    record(
        request,
        "asset.business_updated",
        object_type="domain_asset",
        object_id=pk,
        changes={"before": {k: before[k] for k in fields}, "after": {k: after[k] for k in fields}},
    )
    return after


class BusinessView(APIView):
    permission_classes = [CanReadAssets]

    def patch(self, request, pk):
        data = values(BusinessInput, request.data)
        with transaction.atomic():
            lock_actor(request)
            result = apply_business(request, pk, data)
        return Response({"result": result})


class BatchItem(StrictInput):
    id = serializers.UUIDField()
    version = serializers.IntegerField(min_value=1)


class BatchInput(StrictInput):
    items = BatchItem(many=True, allow_empty=False, max_length=100)
    responsible_user_id = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    tags = serializers.ListField(
        required=False, max_length=10, child=serializers.CharField(max_length=32)
    )

    def validate(self, data):
        if not {"responsible_user_id", "tags"} & set(data):
            raise serializers.ValidationError("请选择批量负责人或标签。")
        ids = [item["id"] for item in data["items"]]
        if len(ids) != len(set(ids)):
            raise serializers.ValidationError("批量列表不能包含重复资产。")
        return data


class BatchView(APIView):
    permission_classes = [CanReadAssets]

    def post(self, request):
        check_role(request, {"domain_admin"})
        data = values(BatchInput, request.data)
        results = []
        with transaction.atomic():
            lock_actor(request)
            for entry in sorted(data["items"], key=lambda v: str(v["id"])):
                try:
                    with transaction.atomic():
                        changes = {k: v for k, v in data.items() if k != "items"}
                        changes["version"] = entry["version"]
                        apply_business(request, entry["id"], values(BusinessInput, changes))
                    results.append({"id": entry["id"], "status": "success"})
                except (APIException, Http404) as exc:
                    code = getattr(exc, "status_code", 404)
                    detail = "资产不存在或不在授权范围内。" if code == 404 else str(exc)
                    results.append({"id": entry["id"], "status": "failed", "error": detail})
                    record(
                        request,
                        "asset.batch_item_rejected",
                        object_type="domain_asset",
                        object_id=entry["id"],
                        outcome="denied",
                        changes={"status": code},
                    )
            record(
                request,
                "asset.batch_completed",
                object_type="domain_asset",
                changes={
                    "requested": len(results),
                    "succeeded": sum(r["status"] == "success" for r in results),
                },
            )
        return Response({"results": results})


class OptionsView(APIView):
    permission_classes = [CanReadAssets]

    def get(self, request):
        projects = projects_for(request.user).order_by("name")
        people = []
        if request.user.securityprofile.role == "domain_admin":
            users = (
                get_user_model()
                .objects.filter(is_active=True)
                .filter(securityprofile__role__in=["owner", "domain_admin"])
                .filter(
                    Q(projectgrant__project__in=projects)
                    | Q(securityprofile__role="domain_admin", securityprofile__all_projects=True)
                )
                .select_related("securityprofile")
                .distinct()
                .order_by("username")
            )
            for user in users[:500]:
                people.append(
                    {
                        "id": user.pk,
                        "name": user.first_name or user.username,
                        "project_ids": [
                            str(pk)
                            for pk in projects.filter(grants__user=user).values_list(
                                "pk", flat=True
                            )
                        ],
                        "all_projects": user.securityprofile.all_projects,
                    }
                )
        record(request, "asset.options.list", object_type="project")
        return Response({"projects": list(projects.values("id", "name")), "people": people})


def csv_cell(value):
    text = "" if value is None else str(value)
    if text.lstrip(" \t\r\n\ufeff").startswith(("=", "+", "-", "@")) or text.startswith(
        ("\t", "\r", "\n", "\ufeff")
    ):
        return "'" + text
    return text


class ExportView(APIView):
    permission_classes = [CanReadAssets]

    def post(self, request):
        if not isinstance(request.data, dict) or set(request.data) - set(Query().fields):
            raise serializers.ValidationError("导出包含不支持的筛选字段。")
        data = values(Query, request.data)
        with transaction.atomic():
            lock_actor(request)
            items = list(filtered_assets(request.user, data)[0][:5001])
            if len(items) > 5000:
                raise serializers.ValidationError("一次最多导出 5000 条，请缩小筛选范围。")
            stream = io.StringIO(newline="")
            writer = csv.writer(stream, quoting=csv.QUOTE_ALL)
            writer.writerow(
                [
                    "域名",
                    "云账号",
                    "项目",
                    "负责人",
                    "用途",
                    "重要程度",
                    "标签",
                    "到期日",
                    "自动续费",
                    "最近观察",
                    "本次未见",
                ]
            )
            for item in items:
                writer.writerow(
                    [
                        csv_cell(v)
                        for v in [
                            item.name,
                            item.account.name,
                            item.project_scope.name,
                            item.owner,
                            item.purpose,
                            item.importance,
                            "、".join(item.tags),
                            item.expires_on,
                            "未知"
                            if item.auto_renew is None
                            else "开启"
                            if item.auto_renew
                            else "关闭",
                            item.last_seen_at.isoformat(),
                            "是" if item.missing_since else "否",
                        ]
                    ]
                )
            record(
                request,
                "asset.export_requested",
                object_type="domain_asset",
                changes={"count": len(items)},
            )
            response = HttpResponse(
                "\ufeff" + stream.getvalue(), content_type="text/csv; charset=utf-8"
            )
            response["Content-Disposition"] = 'attachment; filename="domain-assets.csv"'
            response["Cache-Control"] = "no-store"
            record(
                request,
                "asset.export_released",
                object_type="domain_asset",
                changes={"count": len(items)},
            )
        return response
