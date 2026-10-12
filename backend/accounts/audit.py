import ipaddress

from inventory.models import AuditEvent


def source_ip(request):
    # The only reachable proxy overwrites this header; api has no published host port.
    value = request.META.get("HTTP_X_FORWARDED_FOR") or request.META.get("REMOTE_ADDR", "")
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return None


def record(
    request,
    action,
    *,
    user=None,
    object_type="account",
    object_id="",
    outcome="success",
    changes=None,
):
    if user is None and getattr(request, "user", None) and request.user.is_authenticated:
        user = request.user
    profile = getattr(user, "securityprofile", None) if user else None
    return AuditEvent.objects.create(
        request_id=getattr(request, "request_id", None),
        actor=user.get_username() if user else "anonymous",
        role=profile.role if profile else "",
        source_ip=source_ip(request),
        action=action,
        object_type=object_type,
        object_id=str(object_id),
        outcome=outcome,
        changes=changes or {},
    )
