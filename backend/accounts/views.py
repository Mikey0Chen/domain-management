import hmac
import secrets
from datetime import timedelta

from config.features import demo_available
from django.contrib.auth import authenticate, get_user_model, login, logout
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import transaction
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect
from inventory.models import AuditEvent, Project
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from . import audit
from .models import ProjectGrant, SecurityProfile
from .permissions import ASSET_ROLES, IsAuditor, IsSecurityAdmin, require_recent_auth
from .serializers import AccountInput, InitialPasswordInput, LoginInput
from .throttle import take_attempt

User = get_user_model()


def user_payload(user):
    profile = user.securityprofile
    return {
        "id": user.pk,
        "username": user.username,
        "display_name": user.first_name or user.username,
        "email": user.email,
        "role": profile.role,
        "role_label": profile.get_role_display(),
        "all_projects": profile.all_projects,
        "project_ids": [
            str(value)
            for value in ProjectGrant.objects.filter(user=user).values_list("project_id", flat=True)
        ],
        "is_active": user.is_active,
        "must_change_password": profile.must_change_password,
        "can_read_assets": profile.role in ASSET_ROLES,
        "can_manage_cloud": profile.role == "system_admin"
        or (profile.role == "domain_admin" and profile.all_projects),
        # Demo records are a development and test convenience that production refuses at
        # startup; the client uses this to keep the demo pages out of navigation and landing.
        "demo_enabled": demo_available(),
    }


def pending_user(request):
    if timezone.now().timestamp() > request.session.get("pending_until", 0):
        return None
    user = User.objects.filter(pk=request.session.get("pending_user"), is_active=True).first()
    if not user or not SecurityProfile.objects.filter(user=user).exists():
        return None
    if request.session.get("pending_version") != user.securityprofile.auth_version:
        return None
    # Password changes by trusted administrators invalidate pending challenges too.
    if not hmac.compare_digest(
        request.session.get("pending_hash", ""), user.get_session_auth_hash()
    ):
        return None
    return user


@method_decorator(csrf_protect, name="dispatch")
class PublicAuthView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []


class SessionView(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        return Response(
            {
                "user": user_payload(request.user)
                if request.user and request.user.is_authenticated
                else None,
                "csrf_token": get_token(request),
            }
        )


def finish_login(request, user, profile):
    audit.record(request, "auth.login", user=user, changes={"method": "password"})
    request.session.flush()
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    now = timezone.now().timestamp()
    request.session["verified_at"] = now
    request.session["last_seen"] = now
    request.session["auth_version"] = profile.auth_version
    request.session.set_expiry(8 * 3600)
    return Response({"user": user_payload(user), "csrf_token": get_token(request)})


class LoginView(PublicAuthView):
    def post(self, request):
        values = LoginInput(data=request.data)
        values.is_valid(raise_exception=True)
        username = values.validated_data["username"]
        request.session.flush()
        get_token(request)
        with transaction.atomic():
            if not take_attempt(request, "password:" + username.casefold()):
                audit.record(request, "auth.rate_limited", outcome="denied")
                return Response({"error": "尝试次数过多，请在 15 分钟后重试。"}, status=429)
            candidate = authenticate(request, **values.validated_data)
            if candidate:
                user = (
                    User.objects.select_for_update(no_key=True)
                    .filter(pk=candidate.pk, is_active=True)
                    .first()
                )
            else:
                user = None
            profile = (
                SecurityProfile.objects.select_for_update().filter(user=user).first()
                if user
                else None
            )
            if (
                not user
                or not profile
                or not hmac.compare_digest(user.password, candidate.password)
            ):
                audit.record(request, "auth.password_failed", outcome="denied")
                return Response({"error": "账号或密码错误，或账号不可用。"}, status=400)
            audit.record(request, "auth.password_verified", user=user)
            if profile.must_change_password:
                request.session["pending_user"] = user.pk
                request.session["pending_until"] = (
                    timezone.now() + timedelta(minutes=5)
                ).timestamp()
                request.session["pending_version"] = profile.auth_version
                request.session["pending_hash"] = user.get_session_auth_hash()
                return Response(
                    {
                        "password_change_required": profile.must_change_password,
                        "csrf_token": get_token(request),
                    }
                )
            return finish_login(request, user, profile)


class InitialPasswordView(PublicAuthView):
    def post(self, request):
        values = InitialPasswordInput(data=request.data)
        values.is_valid(raise_exception=True)
        candidate = pending_user(request)
        if not candidate:
            return Response({"error": "登录验证已过期，请重新输入账号密码。"}, status=401)
        with transaction.atomic():
            if not take_attempt(request, "initial-password:" + str(candidate.pk)):
                audit.record(request, "auth.rate_limited", user=candidate, outcome="denied")
                return Response({"error": "尝试次数过多，请在 15 分钟后重试。"}, status=429)
            user = User.objects.select_for_update(no_key=True).get(pk=candidate.pk)
            profile = SecurityProfile.objects.select_for_update().get(user=user)
            if not pending_user(request) or not profile.must_change_password:
                return Response({"error": "账号状态已变化，请重新登录。"}, status=401)
            password = values.validated_data["new_password"]
            try:
                validate_password(password, user=user)
                if user.check_password(password):
                    raise ValidationError("新密码不能与初始密码相同。")
            except ValidationError as error:
                return Response({"error": list(error.messages)}, status=400)
            user.set_password(password)
            user.save(update_fields=["password"])
            profile.must_change_password = False
            profile.auth_version += 1
            profile.save(update_fields=["must_change_password", "auth_version"])
            audit.record(request, "auth.initial_password_changed", user=user)
            return finish_login(request, user, profile)


class LogoutView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        with transaction.atomic():
            audit.record(request, "auth.logout")
            logout(request)
        return Response({"user": None, "csrf_token": get_token(request)})


class ProjectsView(APIView):
    permission_classes = [IsSecurityAdmin]

    def get(self, request):
        data = list(Project.objects.order_by("name").values("id", "name"))
        audit.record(request, "access.projects.list", object_type="project")
        return Response({"results": data})

    def post(self, request):
        require_recent_auth(request)
        if not isinstance(request.data, dict) or set(request.data) != {"name"}:
            return Response({"error": "请仅填写项目名称。"}, status=400)
        name = request.data["name"]
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
            return Response({"error": "项目名称需为 1～80 个字符。"}, status=400)
        with transaction.atomic():
            # All project creation through this endpoint uses the same lock.
            from django.db import connection

            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(740041)")
            if Project.objects.filter(name__iexact=name.strip()).exists():
                return Response({"error": "项目名称已存在。"}, status=409)
            project = Project.objects.create(name=name.strip())
            audit.record(
                request,
                "project.created",
                object_type="project",
                object_id=project.pk,
                changes={"name": project.name},
            )
            return Response({"result": {"id": project.pk, "name": project.name}}, status=201)


def apply_grants(user, profile, values):
    if "role" in values:
        profile.role = values["role"]
    if "all_projects" in values:
        profile.all_projects = values["all_projects"]
    if profile.role != "domain_admin":
        profile.all_projects = False
    if "project_ids" in values:
        ProjectGrant.objects.filter(user=user).delete()
        ProjectGrant.objects.bulk_create(
            [ProjectGrant(user=user, project=project) for project in set(values["project_ids"])]
        )
    profile.auth_version += 1
    profile.save()


class AccountsView(APIView):
    permission_classes = [IsSecurityAdmin]

    def get(self, request):
        users = (
            User.objects.filter(securityprofile__isnull=False)
            .select_related("securityprofile")
            .order_by("id")
        )
        data = [user_payload(user) for user in users[:200]]
        audit.record(request, "access.accounts.list")
        return Response({"results": data})

    def post(self, request):
        require_recent_auth(request)
        values = AccountInput(data=request.data)
        values.is_valid(raise_exception=True)
        data = values.validated_data
        if not data.get("username") or not data.get("role"):
            return Response({"error": "账号和角色为必填项。"}, status=400)
        password = secrets.token_urlsafe(18)
        with transaction.atomic():
            # Serialize account creation, avoiding duplicate-name races across API workers.
            SecurityProfile.objects.select_for_update().get(user=request.user)
            if User.objects.filter(username__iexact=data["username"]).exists():
                return Response({"error": "账号已存在。"}, status=400)
            user = User.objects.create_user(
                username=data["username"],
                password=password,
                first_name=data.get("display_name", ""),
                email=data.get("email", ""),
                is_active=data.get("is_active", True),
            )
            profile = SecurityProfile.objects.create(user=user, role=data["role"])
            apply_grants(user, profile, data)
            audit.record(
                request, "account.created", object_id=user.pk, changes={"after": user_payload(user)}
            )
            return Response({"user": user_payload(user), "initial_password": password}, status=201)


class AccountDetailView(APIView):
    permission_classes = [IsSecurityAdmin]

    def patch(self, request, pk):
        require_recent_auth(request)
        values = AccountInput(data=request.data)
        values.is_valid(raise_exception=True)
        data = values.validated_data
        if "username" in data:
            return Response({"error": "账号名称不能修改。"}, status=400)
        with transaction.atomic():
            user = get_object_or_404(User.objects.select_for_update(no_key=True), pk=pk)
            profile = get_object_or_404(SecurityProfile.objects.select_for_update(), user=user)
            if user.pk == request.user.pk or profile.role in {"security_admin", "system_admin"}:
                raise PermissionDenied(
                    "不能修改自身或其他系统／安全管理员；此类授权需独立管理流程。"
                )
            before = user_payload(user)
            if "is_active" in data:
                user.is_active = data["is_active"]
            if "display_name" in data:
                user.first_name = data["display_name"]
            if "email" in data:
                user.email = data["email"]
            user.save(update_fields=["is_active", "first_name", "email"])
            apply_grants(user, profile, data)
            user = User.objects.select_related("securityprofile").get(pk=pk)
            audit.record(
                request,
                "account.updated",
                object_id=user.pk,
                changes={"before": before, "after": user_payload(user)},
            )
            return Response({"user": user_payload(user)})


class AuditView(APIView):
    permission_classes = [IsAuditor]

    def get(self, request):
        data = list(
            AuditEvent.objects.all()[:100].values(
                "id",
                "occurred_at",
                "actor",
                "role",
                "action",
                "object_type",
                "object_id",
                "outcome",
                "request_id",
                "source_ip",
                "changes",
            )
        )
        audit.record(request, "audit.list", object_type="audit")
        return Response({"results": data})
