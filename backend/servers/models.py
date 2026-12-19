import uuid

from django.conf import settings
from django.db import models

from accounts.tenancy import WorkspaceScopedQuerySet


class ServerQuerySet(WorkspaceScopedQuerySet):
    workspace_field = "workspace"


class ServerMetricSampleQuerySet(WorkspaceScopedQuerySet):
    workspace_field = "server__workspace"


class Server(models.Model):
    """A host running the SiteOps agent. Core shared model — other apps (sitesapp,
    actions, alerts, logstream, terminal) FK to this. Enrollment/connection logic
    belongs to the `servers` app build."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending enrollment"
        ONLINE = "online", "Online"
        OFFLINE = "offline", "Offline"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    # The tenant that owns this server. Sites, metric samples and the agent connection
    # belong to the same workspace through the server.
    workspace = models.ForeignKey("accounts.Workspace", on_delete=models.CASCADE, related_name="servers")
    # Unique within a workspace (two workspaces may both have a "web-1").
    name = models.CharField(max_length=100)
    hostname = models.CharField(max_length=255, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)

    # Enrollment token: single-use, shown once in the install command, hashed at rest.
    enrollment_token_hash = models.CharField(max_length=128, blank=True)
    enrollment_expires_at = models.DateTimeField(null=True, blank=True)

    # Long-lived credential the agent uses after first successful connect.
    auth_token_hash = models.CharField(max_length=128, blank=True)

    last_seen_at = models.DateTimeField(null=True, blank=True)
    # Latest heartbeat payload from the agent, e.g. {"cpu_pct": .., "mem_pct": .., "disk_pct": ..}.
    last_metrics = models.JSONField(default=dict, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="servers_added"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = ServerQuerySet.as_manager()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["workspace", "name"], name="unique_server_name_per_workspace"),
        ]

    def __str__(self) -> str:
        return self.name


class ServerMetricSample(models.Model):
    """One heartbeat's host metrics, kept for charts (pruned after METRICS_RETENTION_DAYS)."""

    server = models.ForeignKey(Server, on_delete=models.CASCADE, related_name="metric_samples")
    ts = models.DateTimeField(db_index=True)
    cpu_pct = models.FloatField(null=True)
    mem_pct = models.FloatField(null=True)
    disk_pct = models.FloatField(null=True)
    load1 = models.FloatField(null=True)
    net_rx_bps = models.FloatField(null=True)
    net_tx_bps = models.FloatField(null=True)
    disk_read_bps = models.FloatField(null=True)
    disk_write_bps = models.FloatField(null=True)

    objects = ServerMetricSampleQuerySet.as_manager()

    class Meta:
        indexes = [models.Index(fields=["server", "ts"], name="servermetric_server_ts")]

    def __str__(self) -> str:
        return f"{self.server_id} @ {self.ts:%Y-%m-%d %H:%M:%S}"
