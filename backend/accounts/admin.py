from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import User, Workspace


@admin.register(Workspace)
class WorkspaceAdmin(admin.ModelAdmin):
    list_display = ("name", "id", "created_at")
    search_fields = ("name",)


@admin.register(User)
class SiteOpsUserAdmin(UserAdmin):
    """Create users and set their SiteOps workspace and role (admin / viewer) from /admin/."""

    list_display = ("username", "email", "workspace", "role", "is_active", "is_staff", "last_login")
    list_filter = ("role", "is_active", "is_staff", "workspace")
    fieldsets = UserAdmin.fieldsets + (("SiteOps", {"fields": ("workspace", "role")}),)
    add_fieldsets = UserAdmin.add_fieldsets + (("SiteOps", {"fields": ("workspace", "role")}),)
