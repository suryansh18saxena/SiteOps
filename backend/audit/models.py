from django.conf import settings
from django.db import models

from accounts.tenancy import WorkspaceScopedQuerySet


class AppendOnlyError(RuntimeError):
    """Raised when code tries to update or delete an audit entry."""


class AuditLogQuerySet(WorkspaceScopedQuerySet):
    workspace_field = "workspace"

    def update(self, **kwargs):
        raise AppendOnlyError("Audit log entries are append-only and cannot be updated.")

    def delete(self):
        raise AppendOnlyError("Audit log entries are append-only and cannot be deleted.")


class AuditLogEntry(models.Model):
    """One row per state-changing action. Append-only: never updated or deleted.

    Create rows via ``audit.services.log_action`` rather than directly.

    ``server_id`` / ``site_id`` are plain id columns (not FKs) on purpose, so an
    entry outlives the server/site it refers to.
    """

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="audit_entries",
        help_text="User who performed the action; null for system events.",
    )
    # Whose audit log this is: the actor's workspace, else the server's/site's. Null for
    # events that belong to no workspace (e.g. a failed login for an unknown username).
    workspace = models.ForeignKey(
        "accounts.Workspace", on_delete=models.SET_NULL, null=True, blank=True, related_name="audit_entries"
    )
    # Snapshot of the username so the entry stays readable if the user is removed.
    actor_username = models.CharField(max_length=150, blank=True, default="")
    action = models.CharField(max_length=64, db_index=True)
    server_id = models.UUIDField(null=True, blank=True, db_index=True)
    site_id = models.IntegerField(null=True, blank=True, db_index=True)
    result = models.CharField(max_length=32, default="success")
    detail = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    objects = AuditLogQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "audit log entry"
        verbose_name_plural = "audit log entries"

    def __str__(self) -> str:
        who = self.actor_username or "system"
        return f"{self.created_at:%Y-%m-%d %H:%M:%S} {who} {self.action} ({self.result})"

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise AppendOnlyError("Audit log entries are append-only and cannot be updated.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnlyError("Audit log entries are append-only and cannot be deleted.")
