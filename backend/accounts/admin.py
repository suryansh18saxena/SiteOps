from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import User


@admin.register(User)
class SiteOpsUserAdmin(UserAdmin):
    """Create users and set their SiteOps role (admin / viewer) from /admin/."""

    list_display = ("username", "email", "role", "is_active", "is_staff", "last_login")
    list_filter = ("role", "is_active", "is_staff")
    fieldsets = UserAdmin.fieldsets + (("SiteOps", {"fields": ("role",)}),)
    add_fieldsets = UserAdmin.add_fieldsets + (("SiteOps", {"fields": ("role",)}),)
