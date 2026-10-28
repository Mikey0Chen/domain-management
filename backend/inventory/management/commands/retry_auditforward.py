from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from inventory import auditforward
from inventory.models import AuditForward


class Command(BaseCommand):
    help = "Requeue audit forwarding rows that exhausted their delivery attempts."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=1000)
        parser.add_argument("--id", dest="forward_id", default="")

    def handle(self, *args, **options):
        if options["limit"] < 1:
            raise CommandError("--limit must be at least 1.")
        queryset = AuditForward.objects.filter(status="failed")
        if options["forward_id"]:
            queryset = queryset.filter(pk=options["forward_id"])
        ids = list(
            queryset.order_by("created_at", "id").values_list("pk", flat=True)[: options["limit"]]
        )
        if not ids:
            self.stdout.write("No failed audit forwarding rows.")
            return
        now = timezone.now()
        AuditForward.objects.filter(pk__in=ids).update(
            status="pending", attempts=0, next_attempt_at=now, lease_until=None
        )
        for forward_id in ids:
            auditforward.audit(
                "audit.forward_requeued",
                forward_id,
                changes={"requeued_by": "operator"},
            )
        self.stdout.write(f"Requeued {len(ids)} audit forwarding row(s).")
