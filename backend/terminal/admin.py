from django.contrib import admin

from .models import TerminalSession


@admin.register(TerminalSession)
class TerminalSessionAdmin(admin.ModelAdmin):
    """Read-only: session recordings are an audit artifact."""

    list_display = ("session_id", "server", "opened_by", "opened_at", "closed_at")
    list_filter = ("server",)
    readonly_fields = ("server", "opened_by", "session_id", "opened_at", "closed_at", "transcript")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
