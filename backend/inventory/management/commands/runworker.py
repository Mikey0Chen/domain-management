import io
import logging
import signal
import threading

from cloudsync.service import run_next
from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.db import close_old_connections
from django.utils import timezone
from reminders.service import run_once as run_reminders

from inventory import auditforward, monitoring
from inventory.models import ServiceHeartbeat


class Command(BaseCommand):
    help = "Heartbeat, housekeeping, sync, reminders, audit forwarding and alert checks."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")

    def handle(self, *args, **options):
        stop = threading.Event()
        next_maintenance = 0
        next_alert_check = 0
        if not options["once"]:
            signal.signal(signal.SIGTERM, lambda *_: stop.set())
            signal.signal(signal.SIGINT, lambda *_: stop.set())
        while not stop.is_set():
            close_old_connections()
            # Database failures propagate so the process restarts and cannot claim to be healthy.
            ServiceHeartbeat.objects.update_or_create(
                name="worker", defaults={"last_seen": timezone.now()}
            )
            logging.getLogger("worker").info("development_worker_heartbeat")
            now = timezone.now().timestamp()
            if now >= next_maintenance:
                call_command("prune_auth_throttles", stdout=io.StringIO())
                call_command("clearsessions", stdout=io.StringIO())
                next_maintenance = now + 24 * 3600
            run_next()
            run_reminders()
            auditforward.deliver_pending()
            if now >= next_alert_check:
                monitoring.run_checks()
                next_alert_check = now + monitoring.CHECK_INTERVAL_SECONDS
            if options["once"]:
                return
            stop.wait(15)
