from django.contrib.auth.models import AbstractUser, UserManager
from django.db import models

from .tenancy import WorkspaceScopedQuerySet


class Workspace(models.Model):
    """A tenant: one team's completely separate SiteOps (servers, sites, alerts, users...).

    Created by public sign-up (its first user becomes the admin). A user belongs to
    exactly one workspace; see ``accounts.tenancy`` for how every query is scoped.
    """

    name = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]

    def __str__(self) -> str:
        return self.name

    @classmethod
    def default_for_superuser(cls) -> "Workspace":
        """The oldest workspace, creating "Default" on a fresh install."""
        workspace = cls.objects.order_by("created_at", "pk").first()
        return workspace or cls.objects.create(name="Default")


class UserQuerySet(WorkspaceScopedQuerySet):
    workspace_field = "workspace"


class SiteOpsUserManager(UserManager):
    def get_queryset(self):
        return UserQuerySet(self.model, using=self._db)

    def create_superuser(self, username, email=None, password=None, **extra_fields):
        extra_fields.setdefault("role", "admin")
        # `manage.py createsuperuser` must yield an admin who can use the app, not one
        # locked out of every API for lack of a workspace.
        if extra_fields.get("workspace") is None and extra_fields.get("workspace_id") is None:
            extra_fields["workspace"] = Workspace.default_for_superuser()
        return super().create_superuser(username, email, password, **extra_fields)

    def for_user(self, user):
        """The members of ``user``'s workspace (none for a user without a workspace)."""
        return self.get_queryset().for_user(user)


class User(AbstractUser):
    """SiteOps user. Extend here (2FA fields, etc.) in the accounts feature build."""

    class Role(models.TextChoices):
        ADMIN = "admin", "Admin"
        VIEWER = "viewer", "Viewer"

    role = models.CharField(max_length=16, choices=Role.choices, default=Role.VIEWER)
    # Nullable only so Django superusers / legacy rows can exist; a non-superuser
    # without a workspace has no API access at all (see accounts.authentication).
    workspace = models.ForeignKey(
        Workspace, on_delete=models.PROTECT, null=True, blank=True, related_name="members"
    )

    objects = SiteOpsUserManager()

    def is_admin(self) -> bool:
        return self.role == self.Role.ADMIN
