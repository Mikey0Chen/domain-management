from datetime import timedelta

from django.utils import timezone
from django.utils.crypto import salted_hmac

from .audit import source_ip
from .models import AuthThrottle


def take_attempt(request, subject, *, limit=8):
    """Caller holds a DB transaction. All workers share bounded attempt windows."""
    now = timezone.now()
    limits = [
        ("ip:" + str(source_ip(request)), 40),
        ("subject:" + subject, limit),
    ]
    for value, maximum in limits:
        key = salted_hmac("auth-throttle", value, algorithm="sha256").hexdigest()
        AuthThrottle.objects.get_or_create(key=key, defaults={"window_start": now})
        bucket = AuthThrottle.objects.select_for_update().get(pk=key)
        if now - bucket.window_start >= timedelta(minutes=15):
            bucket.attempts = 0
            bucket.window_start = now
        if bucket.attempts >= maximum:
            return False
        bucket.attempts += 1
        bucket.save(update_fields=["attempts", "window_start"])
    return True
