from django.contrib import admin

from .models import Dashboard


@admin.register(Dashboard)
class DashboardAdmin(admin.ModelAdmin):
    list_display = ("name", "owner", "is_default", "updated_at")
    list_filter = ("is_default",)
    search_fields = ("name", "owner__username")
