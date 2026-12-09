from rest_framework import serializers

from .models import AuditLogEntry


class AuditLogEntrySerializer(serializers.ModelSerializer):
    actor = serializers.SerializerMethodField()

    class Meta:
        model = AuditLogEntry
        fields = ["id", "actor", "action", "server_id", "site_id", "result", "detail", "created_at"]
        read_only_fields = fields

    def get_actor(self, obj):
        """``{"id", "username"}``, or null for system events."""
        if obj.actor_id is None and not obj.actor_username:
            return None
        return {"id": obj.actor_id, "username": obj.actor_username}
