from django.contrib.auth.models import AbstractUser, UserManager
from django.db import models


class SiteOpsUserManager(UserManager):
    def create_superuser(self, username, email=None, password=None, **extra_fields):
        extra_fields.setdefault("role", "admin")
        return super().create_superuser(username, email, password, **extra_fields)


class User(AbstractUser):
    """SiteOps user. Extend here (2FA fields, etc.) in the accounts feature build."""

    class Role(models.TextChoices):
        ADMIN = "admin", "Admin"
        VIEWER = "viewer", "Viewer"

    role = models.CharField(max_length=16, choices=Role.choices, default=Role.VIEWER)

    objects = SiteOpsUserManager()

    def is_admin(self) -> bool:
        return self.role == self.Role.ADMIN
