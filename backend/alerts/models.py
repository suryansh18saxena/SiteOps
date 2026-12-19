from django.conf import settings
from django.db import models
from django.db.models import Q

from accounts.tenancy import WorkspaceScopedQuerySet


class AlertQuerySet(WorkspaceScopedQuerySet):
    workspace_field = "workspace"


class PushSubscription(models.Model):
    """A browser's Web Push subscription, as returned by
    `PushSubscription.toJSON()`: `{"endpoint": ..., "keys": {"p256dh": ..., "auth": ...}}`.

    One row per browser endpoint; a user can have several (laptop, phone, ...).
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="push_subscriptions"
    )
    endpoint = models.URLField(max_length=1000, unique=True)
    p256dh = models.CharField(max_length=255)
    auth = models.CharField(max_length=255)
    user_agent = models.CharField(max_length=255, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"{self.user} @ {self.endpoint[:60]}"

    def as_subscription_info(self) -> dict:
        """The dict shape pywebpush (and the browser Push API) expects."""
        return {"endpoint": self.endpoint, "keys": {"p256dh": self.p256dh, "auth": self.auth}}


class Alert(models.Model):
    """A condition flagged by one of the periodic checks in `alerts.tasks`.

    Exists mainly for de-duplication: a check that runs every minute opens at
    most one unresolved Alert per (kind, key) and only pushes a notification
    when that alert is first opened. When the condition clears, the alert is
    marked resolved so a later recurrence notifies again.
    """

    class Kind(models.TextChoices):
        SERVER_STALE = "server_stale", "Server heartbeat stale"
        AGENT_DISCONNECTED = "agent_disconnected", "Agent disconnected"
        RESOURCE_THRESHOLD = "resource_threshold", "Resource threshold exceeded"
        SSL_EXPIRY = "ssl_expiry", "SSL certificate expiring"
        SITE_DOWN = "site_down", "Container stopped"
        SITE_UNHEALTHY = "site_unhealthy", "Container unhealthy"
        SITE_HTTP = "site_http", "Website not responding"

    # Always the workspace of the alert's server/site (set in save() if omitted): an
    # alert, and its push notifications, never cross into another workspace.
    workspace = models.ForeignKey("accounts.Workspace", on_delete=models.CASCADE, related_name="alerts")
    kind = models.CharField(max_length=32, choices=Kind.choices)
    # What the alert is about, e.g. "<server uuid>", "<server uuid>:disk_pct", "<hostname>".
    # Unique per workspace while open (two workspaces may watch the same hostname).
    key = models.CharField(max_length=255)
    server = models.ForeignKey(
        "servers.Server", on_delete=models.CASCADE, null=True, blank=True, related_name="alerts"
    )
    title = models.CharField(max_length=200)
    message = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    site = models.ForeignKey(
        "sitesapp.Site", on_delete=models.CASCADE, null=True, blank=True, related_name="alerts"
    )
    # "Someone is on it": silences nothing, but shows the team it has been seen.
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    acknowledged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    objects = AlertQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "kind", "key"],
                condition=Q(resolved_at__isnull=True),
                name="unique_open_alert_per_workspace_kind_key",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.kind}: {self.title}"

    def save(self, *args, **kwargs):
        if self.workspace_id is None:
            server = self.server if self.server_id else (self.site.server if self.site_id else None)
            if server is not None:
                self.workspace_id = server.workspace_id
        super().save(*args, **kwargs)
