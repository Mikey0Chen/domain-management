from django.utils import timezone
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import BasePermission

ASSET_ROLES = {"domain_admin", "owner", "approver"}


class CanReadAssets(BasePermission):
    def has_permission(self, request, view):
        return bool(
            request.user
            and request.user.is_authenticated
            and request.user.securityprofile.role in ASSET_ROLES
        )


class IsSecurityAdmin(BasePermission):
    def has_permission(self, request, view):
        return bool(
            request.user
            and request.user.is_authenticated
            and request.user.securityprofile.role == "security_admin"
        )


class IsAuditor(BasePermission):
    def has_permission(self, request, view):
        return bool(
            request.user
            and request.user.is_authenticated
            and request.user.securityprofile.role == "auditor"
        )


def require_recent_auth(request):
    if timezone.now().timestamp() - request.session.get("verified_at", 0) > 300:
        raise PermissionDenied("此操作需要近期身份确认，请退出后重新登录。")


def scoped_domains(user, queryset):
    profile = user.securityprofile
    if profile.role not in ASSET_ROLES:
        return queryset.none()
    if profile.role == "domain_admin" and profile.all_projects:
        return queryset
    return queryset.filter(project_scope__grants__user=user).distinct()
