from django.contrib import admin

from .models import Site


@admin.register(Site)
class SiteAdmin(admin.ModelAdmin):
    list_display = ("display_name", "container_name", "server", "status", "last_seen_at")
    list_filter = ("status",)
    search_fields = ("display_name", "container_name", "compose_project")
