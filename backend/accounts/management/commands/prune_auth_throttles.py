from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from accounts.models import AuthThrottle


class Command(BaseCommand):
    help = "Remove expired authentication throttle windows (schedule daily)."

    def handle(self, *args, **options):
        count, _ = AuthThrottle.objects.filter(
            window_start__lt=timezone.now() - timedelta(days=1)
        ).delete()
        self.stdout.write(f"Removed {count} expired authentication windows.")
