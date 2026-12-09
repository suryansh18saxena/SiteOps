from django.contrib import admin

from .models import AuditLogEntry


@admin.register(AuditLogEntry)
class AuditLogEntryAdmin(admin.ModelAdmin):
    """Read-only: audit entries are append-only."""

    list_display = ["created_at", "actor_username", "action", "server_id", "site_id", "result"]
    list_filter = ["action", "result"]
    search_fields = ["actor_username", "action", "detail"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
