from django.apps import AppConfig


class InventoryConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "inventory"

    def ready(self):
        from django.db.models.signals import post_save

        from .auditforward import on_audit_event_saved
        from .models import AuditEvent

        post_save.connect(
            on_audit_event_saved, sender=AuditEvent, dispatch_uid="audit_forward_enqueue"
        )
