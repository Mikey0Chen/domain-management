from django.contrib.auth import logout
from django.utils import timezone
from rest_framework.authentication import SessionAuthentication
from rest_framework.exceptions import AuthenticationFailed

from .models import SecurityProfile


class VerifiedSessionAuthentication(SessionAuthentication):
    def authenticate(self, request):
        result = super().authenticate(request)
        if result is None:
            return None
        user, _ = result
        profile = SecurityProfile.objects.filter(user=user).first()
        session = request.session
        now = timezone.now().timestamp()
        started = session.get("verified_at", 0)
        last_seen = session.get("last_seen", 0)
        idle_limit = 1800 if profile and profile.role == "owner" else 900
        if (
            profile is None
            or profile.must_change_password
            or session.get("auth_version") != profile.auth_version
            or not started
            or now - started >= 8 * 3600
            or now - last_seen >= idle_limit
        ):
            logout(request._request)
            raise AuthenticationFailed("会话已失效，请重新登录。")
        session["last_seen"] = now
        return user, None

    def authenticate_header(self, request):
        return "Session"
