from rest_framework import serializers


class PushKeysSerializer(serializers.Serializer):
    p256dh = serializers.CharField(max_length=255)
    auth = serializers.CharField(max_length=255)


class PushSubscriptionSerializer(serializers.Serializer):
    """Validates the JSON produced by the browser's `PushSubscription.toJSON()`."""

    endpoint = serializers.URLField(max_length=1000)
    keys = PushKeysSerializer()

    def validate_endpoint(self, value: str) -> str:
        if not value.startswith("https://"):
            raise serializers.ValidationError("Push endpoint must be an https URL.")
        return value


class UnsubscribeSerializer(serializers.Serializer):
    endpoint = serializers.URLField(max_length=1000)


class AlertSerializer(serializers.ModelSerializer):
    server_name = serializers.CharField(source="server.name", read_only=True, default=None)
    site_name = serializers.SerializerMethodField()
    acknowledged_by = serializers.CharField(source="acknowledged_by.username", read_only=True, default=None)

    class Meta:
        from .models import Alert

        model = Alert
        fields = [
            "id", "kind", "title", "message", "server", "server_name", "site", "site_name",
            "created_at", "resolved_at", "acknowledged_at", "acknowledged_by",
        ]
        read_only_fields = fields

    def get_site_name(self, alert):
        return str(alert.site) if alert.site_id else None
