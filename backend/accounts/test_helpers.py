import secrets

from django.contrib.auth import get_user_model
from django.utils import timezone

from accounts.models import SecurityProfile


def create_test_user(username="test-user", role="domain_admin", all_projects=True):
    password = secrets.token_urlsafe(20)
    user = get_user_model().objects.create_user(username=username, password=password)
    SecurityProfile.objects.create(
        user=user,
        role=role,
        all_projects=all_projects,
        must_change_password=False,
    )
    return user, password, None


def verified_session(client, user):
    client.force_login(user)
    session = client.session
    session["verified_at"] = timezone.now().timestamp()
    session["last_seen"] = timezone.now().timestamp()
    session["auth_version"] = user.securityprofile.auth_version
    session.save()
