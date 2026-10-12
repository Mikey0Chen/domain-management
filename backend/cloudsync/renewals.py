"""Renewal decisions are internal; successful snapshots alone supply verification."""

from datetime import timedelta

from accounts.audit import record
from accounts.permissions import CanReadAssets, scoped_domains
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from .business import Conflict, StrictInput, check_role, lock_actor, values
from .models import ACTIVE_RENEWAL_STATUSES, DomainAsset, RenewalEvent, RenewalRequest


def scoped_renewals(user):
    return RenewalRequest.objects.filter(
        asset_id__in=scoped_domains(user, DomainAsset.objects.all()).values("pk")
    )


def payload(item, detail=False):
    result = {
        "id": item.pk,
        "asset_id": item.asset_id,
        "domain": item.domain_name,
        "project": item.asset.project_scope.name,
        "decision": item.decision,
        "reason": item.reason,
        "status": item.status,
        "status_label": item.get_status_display(),
        "version": item.version,
        "requester_id": item.requester_id,
        "requester": item.requester.username,
        "baseline_expires_on": item.baseline_expires_on,
        "current_expires_on": item.asset.expires_on,
        "auto_renew": item.asset.auto_renew,
        "stale": item.asset.last_seen_at < timezone.now() - timedelta(hours=24),
        "missing": item.asset.missing_since is not None,
        "created_at": item.created_at,
        "execution_registered_at": item.execution_registered_at,
        "verified_at": item.verified_at,
        "verified_expires_on": item.verified_expires_on,
        "verification_run_id": item.verification_run_id,
    }
    if detail:
        result["events"] = list(item.events.values("actor", "action", "note", "occurred_at"))
        result["cloud_request_ids"] = (
            item.verification_run.request_ids if item.verification_run_id else []
        )
    return result


class Submission(StrictInput):
    submission_key = serializers.UUIDField()
    decision = serializers.ChoiceField(choices=["renew", "abandon"])
    reason = serializers.CharField(max_length=1000)
    baseline_expires_on = serializers.DateField()


class SubmitView(APIView):
    permission_classes = [CanReadAssets]

    def post(self, request, pk):
        check_role(request, {"domain_admin", "owner"})
        data = values(Submission, request.data)
        try:
            with transaction.atomic():
                lock_actor(request)
                asset = get_object_or_404(
                    DomainAsset.objects.select_for_update().filter(
                        pk__in=scoped_domains(request.user, DomainAsset.objects.all()).values("pk")
                    ),
                    pk=pk,
                )
                existing = RenewalRequest.objects.filter(
                    submission_key=data["submission_key"]
                ).first()
                if existing:
                    if (
                        existing.requester_id != request.user.pk
                        or existing.asset_id != pk
                        or any(
                            getattr(existing, k) != data[k]
                            for k in ("decision", "reason", "baseline_expires_on")
                        )
                    ):
                        raise Conflict("申请标识已使用，请刷新后重试。")
                    return Response({"result": payload(existing, True)})
                if not asset.expires_on or asset.expires_on != data["baseline_expires_on"]:
                    raise Conflict("到期日期未知或已经变化，请刷新台账核实。")
                if RenewalRequest.objects.filter(
                    domain_name=asset.name, status__in=ACTIVE_RENEWAL_STATUSES
                ).exists():
                    raise Conflict("该域名已有未结束的申请，请先处理已有流程。")
                item = RenewalRequest.objects.create(
                    asset=asset, domain_name=asset.name, requester=request.user, **data
                )
                RenewalEvent.objects.create(
                    renewal=item, actor=request.user.username, action="submitted", note=item.reason
                )
                record(
                    request,
                    "renewal.submitted",
                    object_type="renewal",
                    object_id=item.pk,
                    changes={
                        "asset_id": str(pk),
                        "decision": item.decision,
                        "baseline": str(item.baseline_expires_on),
                        "reason": item.reason,
                    },
                )
                return Response({"result": payload(item, True)}, status=201)
        except IntegrityError:
            raise Conflict("该域名或申请标识已有流程，请刷新后核对。") from None


class ListQuery(serializers.Serializer):
    status = serializers.ChoiceField(
        choices=["all"] + [s for s, _ in RenewalRequest._meta.get_field("status").choices],
        default="all",
    )
    page = serializers.IntegerField(default=1, min_value=1, max_value=10000)
    q = serializers.CharField(default="", allow_blank=True, max_length=100)


class RenewalsView(APIView):
    permission_classes = [CanReadAssets]

    def get(self, request):
        data = values(ListQuery, request.query_params)
        items = scoped_renewals(request.user).select_related("asset__project_scope", "requester")
        if data["status"] != "all":
            items = items.filter(status=data["status"])
        if data["q"]:
            items = items.filter(domain_name__icontains=data["q"])
        offset = (data["page"] - 1) * 20
        result = {
            "count": items.count(),
            "results": [payload(i) for i in items[offset : offset + 20]],
        }
        record(request, "renewal.list", object_type="renewal")
        return Response(result)


class Transition(StrictInput):
    version = serializers.IntegerField(min_value=1)
    action = serializers.ChoiceField(choices=["approve", "reject", "execute", "cancel"])
    note = serializers.CharField(max_length=1000)


class RenewalView(APIView):
    permission_classes = [CanReadAssets]

    def get(self, request, pk):
        item = get_object_or_404(scoped_renewals(request.user), pk=pk)
        result = payload(item, True)
        record(request, "renewal.detail", object_type="renewal", object_id=pk)
        return Response({"result": result})

    def post(self, request, pk):
        data = values(Transition, request.data)
        with transaction.atomic():
            lock_actor(request)
            candidate = get_object_or_404(scoped_renewals(request.user), pk=pk)
            # Consistent lock order with business edits and sync: asset -> renewal.
            asset = DomainAsset.objects.select_for_update().get(pk=candidate.asset_id)
            item = get_object_or_404(
                RenewalRequest.objects.select_for_update().filter(
                    pk__in=scoped_renewals(request.user).values("pk")
                ),
                pk=pk,
            )
            if data["version"] != item.version:
                raise Conflict()
            action = data["action"]
            before = item.status
            if action in {"approve", "reject"}:
                check_role(request, {"approver"})
                if item.requester_id == request.user.pk:
                    raise PermissionDenied("不能审批自己的申请。")
                if item.status != "pending":
                    raise Conflict("只有待审批申请可以批准或退回。")
                if action == "approve" and asset.expires_on != item.baseline_expires_on:
                    raise Conflict("到期日期已变化，请退回后重新核实申请。")
                item.status = (
                    "rejected"
                    if action == "reject"
                    else "approved"
                    if item.decision == "renew"
                    else "observing"
                )
            elif action == "execute":
                check_role(request, {"domain_admin"})
                if item.status != "approved" or item.decision != "renew":
                    raise Conflict("只有已批准续费的申请可以登记执行。")
                item.status = "verifying"
                item.execution_registered_at = timezone.now()
            else:
                check_role(request, {"domain_admin", "owner"})
                permitted = item.status == "pending" and item.requester_id == request.user.pk
                permitted = permitted or (
                    request.user.securityprofile.role == "domain_admin"
                    and item.status in ACTIVE_RENEWAL_STATUSES
                )
                if not permitted:
                    raise PermissionDenied("当前状态或角色不能撤销此申请。")
                item.status = "cancelled"
            item.version += 1
            item.save()
            RenewalEvent.objects.create(
                renewal=item, actor=request.user.username, action=action, note=data["note"]
            )
            record(
                request,
                "renewal." + action,
                object_type="renewal",
                object_id=pk,
                changes={
                    "before": before,
                    "after": item.status,
                    "note": data["note"],
                    "version": item.version,
                },
            )
            return Response({"result": payload(item, True)})
