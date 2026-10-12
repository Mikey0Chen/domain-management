from django.contrib.auth import get_user_model
from django.db.models import Exists, OuterRef, Q


def eligible_owners(project_id):
    return (
        get_user_model()
        .objects.filter(is_active=True, securityprofile__role__in=["owner", "domain_admin"])
        .filter(
            Q(projectgrant__project_id=project_id)
            | Q(securityprofile__role="domain_admin", securityprofile__all_projects=True)
        )
    )


def with_responsibility(queryset):
    eligible = eligible_owners(OuterRef("project_scope_id")).filter(
        pk=OuterRef("responsible_user_id")
    )
    return queryset.annotate(responsible_valid=Exists(eligible))


def responsible_valid(item):
    if hasattr(item, "responsible_valid"):
        return item.responsible_valid
    return (
        bool(item.responsible_user_id)
        and eligible_owners(item.project_scope_id).filter(pk=item.responsible_user_id).exists()
    )
