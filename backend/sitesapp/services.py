"""Auto-discovery: turns agent `docker_event` messages into `Site` rows.

Owned by `sitesapp` per CONTRACTS.md. Called by `servers`'s `AgentConsumer`
whenever the agent sends a `docker_event` message:

    sitesapp.services.handle_docker_event(server, event_type, payload)

This is a plain synchronous function (it just does ORM writes) — if the
caller is an `AsyncWebsocketConsumer`, wrap the call in
`channels.db.database_sync_to_async` on that side.

`event_type` is expected to be the inner `event` field of the docker_event
payload (e.g. "start", "die", "stop", "destroy") — but as a defensive
fallback, if it's empty we also check `payload["event"]`, in case the caller
passes the raw payload through unchanged.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from django.utils import timezone

from servers.metrics import SITE_METRICS, coerce_number
from servers.models import Server

from .models import Site, SiteMetricSample

MANAGED_LABEL = "siteops.managed"
DOMAIN_LABEL = "siteops.domain"
DOMAIN_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


def clean_domain(value: Any) -> str:
    """A lower-case public hostname, or "" if the value isn't one (no scheme, path or port)."""
    if not isinstance(value, str):
        return ""
    value = value.strip().lower().rstrip(".")
    return value if DOMAIN_RE.match(value) else ""

# docker_event payload `event` values that mean "this container is up".
START_EVENTS = {"start", "started", "create", "created", "restart", "unpause"}
# ... and values that mean "this container is gone/stopping".
STOP_EVENTS = {"stop", "stopped", "die", "died", "kill", "killed", "destroy", "destroyed", "remove", "removed", "pause"}


def _is_excluded(labels: dict[str, Any]) -> bool:
    """Every container the agent reports is a site unless its label opts it out."""
    return str(labels.get(MANAGED_LABEL, "")).strip().lower() in ("false", "0", "no")


def handle_docker_event(server: Server, event_type: str | None, payload: dict[str, Any]) -> Site | None:
    """Create/update (start) or deactivate (stop) a `Site` for a container.

    Returns the affected `Site`, or `None` if the event was ignored (container
    labelled `siteops.managed=false`, or the event type isn't one we track).
    """
    payload = payload or {}
    labels = payload.get("labels") or {}

    if _is_excluded(labels):
        return None

    container_name = payload.get("container_name") or payload.get("container_id") or ""
    if not container_name:
        return None

    event = str(event_type or payload.get("event") or "").strip().lower()
    compose_project = labels.get("com.docker.compose.project", "") or ""
    now = timezone.now()

    if event in START_EVENTS:
        site, _created = Site.objects.update_or_create(
            server=server,
            container_name=container_name,
            defaults={
                "compose_project": compose_project,
                "status": Site.Status.ACTIVE,
                "last_seen_at": now,
            },
        )
        updates = []
        if not site.display_name:
            site.display_name = container_name
            updates.append("display_name")
        domain = clean_domain(labels.get(DOMAIN_LABEL))
        if domain and site.domain != domain:
            site.domain = domain
            updates.append("domain")
        if updates:
            site.save(update_fields=updates)
        return site

    if event in STOP_EVENTS:
        site = Site.objects.filter(server=server, container_name=container_name).first()
        if site is None:
            # Never seen this container start (e.g. we missed its start event) —
            # nothing to deactivate, and we never create a Site directly as inactive.
            return None
        site.status = Site.Status.INACTIVE
        site.last_seen_at = now
        site.save(update_fields=["status", "last_seen_at"])
        return site

    return None


# -- per-container heartbeat metrics -------------------------------------------

MAX_CONTAINERS_PER_HEARTBEAT = 500
CONTAINER_NUMERIC_KEYS = ("cpu_pct", "mem_bytes", "mem_limit_bytes", "mem_pct", "net_rx_bps", "net_tx_bps")
_MAX_RESTART_COUNT = 2**31 - 1


def _short_str(value: Any, limit: int) -> str | None:
    return value[:limit] if isinstance(value, str) else None


def _restart_count(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= _MAX_RESTART_COUNT:
        return None
    return value


def _clean_container_metrics(item: dict[str, Any]) -> dict[str, Any]:
    """Whitelisted, type-checked copy of one `containers[]` entry from the agent."""
    clean: dict[str, Any] = {
        "name": _short_str(item.get("name"), 255),
        "id": _short_str(item.get("id"), 128),
        "status": _short_str(item.get("status"), 32),
        "health": _short_str(item.get("health"), 32),
        "restart_count": _restart_count(item.get("restart_count")),
    }
    for key in CONTAINER_NUMERIC_KEYS:
        clean[key] = coerce_number(item.get(key))
    return clean


def record_container_metrics(server: Server, containers: Any, ts: datetime | None = None) -> int:
    """Apply the `containers` list of an agent heartbeat to that server's Sites.

    For every container whose name matches an existing Site on `server`: update
    Site.last_metrics/health/restart_count/last_seen_at and add a SiteMetricSample.
    Unknown containers are ignored (auto-discovery via docker events creates Sites,
    not this). Input is semi-trusted agent JSON: malformed entries are skipped and
    non-numeric values stored as null. Returns the number of samples written.
    """
    if not isinstance(containers, list):
        return 0
    ts = ts or timezone.now()

    by_name: dict[str, dict[str, Any]] = {}
    for item in containers[:MAX_CONTAINERS_PER_HEARTBEAT]:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if isinstance(name, str) and 0 < len(name) <= 255:
            by_name[name] = item
    if not by_name:
        return 0

    sites = list(Site.objects.filter(server=server, container_name__in=list(by_name)))
    samples = []
    for site in sites:
        metrics = _clean_container_metrics(by_name[site.container_name])
        site.last_metrics = metrics
        site.health = metrics["health"] or ""
        if metrics["restart_count"] is not None:
            site.restart_count = metrics["restart_count"]
        site.last_seen_at = ts
        samples.append(
            SiteMetricSample(site=site, ts=ts, **{field: metrics.get(field) for field in SITE_METRICS})
        )
    if sites:
        Site.objects.bulk_update(sites, ["last_metrics", "health", "restart_count", "last_seen_at"])
        SiteMetricSample.objects.bulk_create(samples)
    return len(samples)
