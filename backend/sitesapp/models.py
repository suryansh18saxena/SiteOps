from django.db import models

from accounts.tenancy import WorkspaceScopedQuerySet
from servers.models import Server


class SiteQuerySet(WorkspaceScopedQuerySet):
    workspace_field = "server__workspace"


class SiteMetricSampleQuerySet(WorkspaceScopedQuerySet):
    workspace_field = "site__server__workspace"


class Site(models.Model):
    """A discovered container ("site") running on a managed `Server`.

    Created/updated by auto-discovery (see `sitesapp.services.handle_docker_event`)
    from `docker_event` messages the agent sends for every running container not
    labelled `siteops.managed=false`. A site that stops is marked `inactive` so history is
    kept; only an admin removes one (DELETE /api/sites/<id>/).
    """

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        INACTIVE = "inactive", "Inactive"

    server = models.ForeignKey(Server, on_delete=models.CASCADE, related_name="sites")
    container_name = models.CharField(max_length=255)
    compose_project = models.CharField(max_length=255, blank=True, default="")
    display_name = models.CharField(max_length=255, blank=True, default="")
    # Public hostname this site is served on (label `siteops.domain`, or set by an admin).
    # Drives the HTTPS reachability and certificate-expiry checks; "" = not checked.
    domain = models.CharField(max_length=253, blank=True, default="")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ACTIVE)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    # Latest per-container metrics from the agent heartbeat (see record_container_metrics).
    last_metrics = models.JSONField(default=dict, blank=True)
    # Docker healthcheck status ("healthy"/"unhealthy"/"starting"), "" if none.
    health = models.CharField(max_length=32, blank=True, default="")
    restart_count = models.IntegerField(default=0)

    objects = SiteQuerySet.as_manager()

    class Meta:
        # One row per (server, container) so a start/stop event updates the
        # same Site in place instead of creating duplicates.
        constraints = [
            models.UniqueConstraint(fields=["server", "container_name"], name="unique_site_per_server_container"),
        ]
        ordering = ["display_name", "container_name"]

    def __str__(self) -> str:
        return self.display_name or self.container_name


class SiteMetricSample(models.Model):
    """One heartbeat's metrics for a site's container (pruned after METRICS_RETENTION_DAYS)."""

    site = models.ForeignKey(Site, on_delete=models.CASCADE, related_name="metric_samples")
    ts = models.DateTimeField(db_index=True)
    cpu_pct = models.FloatField(null=True)
    mem_pct = models.FloatField(null=True)
    mem_bytes = models.FloatField(null=True)
    net_rx_bps = models.FloatField(null=True)
    net_tx_bps = models.FloatField(null=True)

    objects = SiteMetricSampleQuerySet.as_manager()

    class Meta:
        indexes = [models.Index(fields=["site", "ts"], name="sitemetric_site_ts")]

    def __str__(self) -> str:
        return f"{self.site_id} @ {self.ts:%Y-%m-%d %H:%M:%S}"
