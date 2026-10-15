from inventory.models import Project
from rest_framework import serializers


class LoginInput(serializers.Serializer):
    username = serializers.RegexField(r"^[A-Za-z0-9._-]{3,80}$")
    password = serializers.CharField(max_length=256, trim_whitespace=False, write_only=True)


class InitialPasswordInput(serializers.Serializer):
    new_password = serializers.CharField(
        max_length=256, min_length=12, trim_whitespace=False, write_only=True
    )


class AccountInput(serializers.Serializer):
    username = serializers.RegexField(r"^[A-Za-z0-9._-]{3,80}$", required=False)
    display_name = serializers.CharField(max_length=80, required=False, allow_blank=True)
    email = serializers.EmailField(max_length=254, required=False, allow_blank=True)
    role = serializers.ChoiceField(
        choices=["domain_admin", "owner", "approver", "auditor"], required=False
    )
    all_projects = serializers.BooleanField(required=False)
    project_ids = serializers.PrimaryKeyRelatedField(
        queryset=Project.objects.all(), many=True, required=False
    )
    is_active = serializers.BooleanField(required=False)

    def to_internal_value(self, data):
        if isinstance(data, dict) and set(data) - set(self.fields):
            raise serializers.ValidationError({"non_field_errors": ["请求包含不允许修改的字段。"]})
        return super().to_internal_value(data)
