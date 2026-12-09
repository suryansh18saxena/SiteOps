from rest_framework import serializers

from .models import Server


class ServerSerializer(serializers.ModelSerializer):
    class Meta:
        model = Server
        fields = [
            "id",
            "name",
            "hostname",
            "status",
            "last_seen_at",
            "last_metrics",
            "enrollment_expires_at",
            "created_at",
        ]
        read_only_fields = fields


class AddServerSerializer(serializers.ModelSerializer):
    """Input for the add-server endpoint. Token fields are never accepted or returned here."""

    class Meta:
        model = Server
        fields = ["name"]

    def validate_name(self, value: str) -> str:
        value = value.strip()
        if not value:
            raise serializers.ValidationError("This field may not be blank.")
        return value
