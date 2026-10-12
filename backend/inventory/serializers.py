from django.utils import timezone
from rest_framework import serializers

from .models import DemoDomain


class DomainQuery(serializers.Serializer):
    q = serializers.CharField(required=False, default="", allow_blank=True, max_length=100)
    risk = serializers.ChoiceField(choices=["all", "due", "unassigned", "expired"], default="all")
    page = serializers.IntegerField(default=1, min_value=1, max_value=10000)


class DemoDomainSerializer(serializers.ModelSerializer):
    days_remaining = serializers.SerializerMethodField()

    def get_days_remaining(self, obj):
        return (obj.expires_on - timezone.localdate()).days

    class Meta:
        model = DemoDomain
        fields = [
            "id",
            "name",
            "project",
            "owner",
            "purpose",
            "expires_on",
            "auto_renew",
            "importance",
            "days_remaining",
            "updated_at",
        ]
