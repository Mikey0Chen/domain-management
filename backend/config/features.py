"""Feature switches derived from settings, shared by views and the session payload."""

from django.conf import settings


def demo_available():
    """Demo records exist only in development and test.

    Production refuses ENABLE_DEMO at startup, so the demo endpoints answer 404 there. The session
    payload exposes the same answer so the client never routes anyone to the demo pages.
    """
    return bool(settings.ENABLE_DEMO) and settings.APP_ENV in {"development", "test"}
