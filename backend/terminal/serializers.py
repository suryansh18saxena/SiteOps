from rest_framework import serializers

from .models import TerminalSession


class TerminalSessionSerializer(serializers.ModelSerializer):
    server_name = serializers.CharField(read_only=True)
    opened_by_username = serializers.CharField(source="opened_by.username", read_only=True)

    class Meta:
        model = TerminalSession
        fields = [
            "id", "session_id", "server", "server_name", "opened_by",
            "opened_by_username", "opened_at", "closed_at",
        ]
        read_only_fields = fields


class TerminalSessionDetailSerializer(TerminalSessionSerializer):
    class Meta(TerminalSessionSerializer.Meta):
        fields = TerminalSessionSerializer.Meta.fields + ["events", "transcript"]
        read_only_fields = fields
