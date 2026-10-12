from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from inventory.models import ServiceHeartbeat


class Command(BaseCommand):
    help = "Fail if the worker heartbeat is missing or older than 45 seconds."

    def handle(self, *args, **options):
        if not ServiceHeartbeat.objects.filter(
            name="worker", last_seen__gte=timezone.now() - timedelta(seconds=45)
        ).exists():
            raise CommandError("Worker heartbeat is unavailable.")
