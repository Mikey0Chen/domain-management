from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from inventory.models import AuditEvent

from cloudsync.models import CloudAccount


class Command(BaseCommand):
    help = "Enable or disable a registered cloud connection; running commits check this state."

    def add_arguments(self, parser):
        parser.add_argument("slug")
        group = parser.add_mutually_exclusive_group(required=True)
        group.add_argument("--enable", action="store_true")
        group.add_argument("--disable", action="store_true")

    def handle(self, *args, **options):
        with transaction.atomic():
            account = CloudAccount.objects.select_for_update().filter(slug=options["slug"]).first()
            if not account:
                raise CommandError("Unknown connection.")
            before = account.enabled
            account.enabled = options["enable"]
            account.next_sync_at = timezone.now()
            account.save(update_fields=["enabled", "next_sync_at"])
            AuditEvent.objects.create(
                actor="set_cloud_state",
                action="cloud.account_state_changed",
                object_type="cloud_account",
                object_id=str(account.pk),
                changes={"before": before, "after": account.enabled},
            )
        self.stdout.write("Connection state updated.")
