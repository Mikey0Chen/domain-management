"""Verification of executed renewals inside a successful snapshot transaction."""

from inventory.models import AuditEvent

from .models import RenewalEvent, RenewalRequest


def verify_snapshot(asset, run, now):
    """Called inside the successful full-snapshot transaction while asset is locked."""
    item = (
        RenewalRequest.objects.select_for_update().filter(asset=asset, status="verifying").first()
    )
    if not item or not item.execution_registered_at or not run.started_at:
        return
    if run.started_at <= item.execution_registered_at:
        return
    if not asset.expires_on or asset.expires_on <= item.baseline_expires_on:
        return
    item.status, item.verified_at = "verified", now
    item.verified_expires_on, item.verification_run = asset.expires_on, run
    item.version += 1
    item.save()
    note = f"完整同步观察到到期日由 {item.baseline_expires_on} 延长至 {asset.expires_on}。"
    RenewalEvent.objects.create(renewal=item, actor="sync_worker", action="verified", note=note)
    AuditEvent.objects.create(
        actor="sync_worker",
        action="renewal.verified",
        object_type="renewal",
        object_id=str(item.pk),
        changes={
            "sync_run_id": str(run.pk),
            "before": str(item.baseline_expires_on),
            "after": str(asset.expires_on),
        },
    )
