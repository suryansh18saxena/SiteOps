"""Periodic checks, scheduled by CELERY_BEAT_SCHEDULE in settings.py.

Each task opens an `Alert` (and pushes a notification) the first time a
condition is seen, stays quiet while it persists, and resolves the alert once
it clears. Each returns the list of alert keys currently flagged.
"""
from __future__ import annotations

import logging
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from servers.models import Server
from sitesapp.models import Site

from . import services
from .models import Alert

logger = logging.getLogger(__name__)

# Defaults; override by defining the same-named setting.
DEFAULTS = {
    # An "online" server whose last heartbeat is older than this is flagged.
    "ALERTS_SERVER_STALE_SECONDS": 180,
    # A metric at or above its threshold (percent) is flagged.
    "ALERTS_RESOURCE_THRESHOLDS": {"cpu_pct": 90, "mem_pct": 90, "disk_pct": 90},
    # A certificate with this many days or fewer left is flagged.
    "ALERTS_SSL_EXPIRY_DAYS": 14,
    # Send a "resolved" push when an alert clears.
    "ALERTS_NOTIFY_RECOVERY": True,
    # A stopped container is only reported while it was seen running this recently;
    # older ones are treated as retired, not as an incident.
    "ALERTS_SITE_DOWN_WINDOW_HOURS": 24,
}

METRIC_LABELS = {"cpu_pct": "CPU", "mem_pct": "Memory", "disk_pct": "Disk"}


def _setting(name: str):
    return getattr(settings, name, DEFAULTS[name])


def _open_alert(
    kind: str, key: str, title: str, message: str, server: Server | None = None, site: Site | None = None
) -> bool:
    """Open an alert unless one is already open for (kind, key). Notifies only
    when newly opened. Returns True if a new alert was created."""
    if Alert.objects.filter(kind=kind, key=key, resolved_at__isnull=True).exists():
        return False
    try:
        with transaction.atomic():
            Alert.objects.create(kind=kind, key=key, server=server, site=site, title=title, message=message)
    except IntegrityError:  # another worker opened it concurrently
        return False
    logger.warning("ALERT %s: %s — %s", kind, title, message)
    services.notify_all(title, message)
    return True


def _resolve_cleared(kind: str, still_flagged: list[str], quiet_keys=()) -> int:
    """Resolve open alerts of `kind` whose condition is no longer flagged, and send a
    "resolved" notification for each (except keys in `quiet_keys`)."""
    cleared = list(
        Alert.objects.filter(kind=kind, resolved_at__isnull=True).exclude(key__in=still_flagged)
    )
    if not cleared:
        return 0
    now = timezone.now()
    Alert.objects.filter(pk__in=[alert.pk for alert in cleared]).update(resolved_at=now)
    if _setting("ALERTS_NOTIFY_RECOVERY"):
        for alert in cleared:
            if alert.key in quiet_keys:
                continue
            minutes = max(1, int((now - alert.created_at).total_seconds() // 60))
            services.notify_recovered(f"Resolved: {alert.title}", f"Cleared after {minutes} min.")
    return len(cleared)


@shared_task
def check_server_health() -> list[str]:
    """Flag servers marked online whose last heartbeat is stale, and mark them offline.

    A server only gets here when its agent connection went away without the control
    plane noticing (the control plane itself was restarted or crashed, or the socket
    is half-open). Without the status flip it would show as "online" forever. The
    alert stays open until the server is online again with a fresh heartbeat.
    """
    stale_after = timedelta(seconds=_setting("ALERTS_SERVER_STALE_SECONDS"))
    cutoff = timezone.now() - stale_after
    for server in Server.objects.filter(status=Server.Status.ONLINE, last_seen_at__lt=cutoff):
        _open_alert(
            Alert.Kind.SERVER_STALE,
            str(server.id),
            f"{server.name}: no heartbeat",
            f"{server.name} is marked online but was last seen at "
            f"{server.last_seen_at:%Y-%m-%d %H:%M:%S} UTC.",
            server=server,
        )
        # Conditional on the stale timestamp so a heartbeat that lands right now wins.
        Server.objects.filter(
            pk=server.pk, status=Server.Status.ONLINE, last_seen_at__lt=cutoff
        ).update(status=Server.Status.OFFLINE)

    recovered = Server.objects.filter(status=Server.Status.ONLINE, last_seen_at__gte=cutoff)
    still_flagged = [
        key
        for key in Alert.objects.filter(
            kind=Alert.Kind.SERVER_STALE, resolved_at__isnull=True
        ).values_list("key", flat=True)
        if key not in {str(pk) for pk in recovered.values_list("pk", flat=True)}
    ]
    # Alerts for servers that were removed cascade away with the server.
    _resolve_cleared(Alert.Kind.SERVER_STALE, still_flagged)
    return still_flagged


@shared_task
def check_ssl_expiry() -> list[str]:
    """Flag sites whose TLS certificate expires soon.

    Only sites with a `domain` are checked (label `siteops.domain` or set in the UI).
    """
    warn_within = timedelta(days=_setting("ALERTS_SSL_EXPIRY_DAYS"))
    now = timezone.now()
    flagged = []
    unchecked = []
    skipped = 0
    for site in Site.objects.filter(status=Site.Status.ACTIVE).select_related("server"):
        hostname = services.get_site_hostname(site)
        if not hostname:
            skipped += 1
            continue
        if hostname in flagged or hostname in unchecked:
            continue
        expires_at = services.get_certificate_expiry(hostname)
        if expires_at is None:
            # Unknown, not healthy: keep any existing alert open rather than resolving it.
            unchecked.append(hostname)
            continue
        if expires_at - now <= warn_within:
            flagged.append(hostname)
            days_left = (expires_at - now).days
            state = "has expired" if expires_at <= now else f"expires in {days_left} day(s)"
            _open_alert(
                Alert.Kind.SSL_EXPIRY,
                hostname,
                f"{hostname}: certificate {'expired' if expires_at <= now else 'expiring'}",
                f"The TLS certificate for {hostname} {state} ({expires_at:%Y-%m-%d}).",
                server=site.server,
                site=site,
            )
    if skipped:
        logger.debug("check_ssl_expiry: %d site(s) have no domain set", skipped)
    _resolve_cleared(Alert.Kind.SSL_EXPIRY, flagged + unchecked)
    return flagged


@shared_task
def check_resource_thresholds() -> list[str]:
    """Flag online servers whose last reported CPU/memory/disk usage is at or
    above its threshold. Keys are "<server id>:<metric>"."""
    thresholds = _setting("ALERTS_RESOURCE_THRESHOLDS")
    flagged = []
    for server in Server.objects.filter(status=Server.Status.ONLINE):
        metrics = server.last_metrics
        if not isinstance(metrics, dict):
            continue
        for metric, threshold in thresholds.items():
            value = metrics.get(metric)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            if value < threshold:
                continue
            key = f"{server.id}:{metric}"
            flagged.append(key)
            label = METRIC_LABELS.get(metric, metric)
            _open_alert(
                Alert.Kind.RESOURCE_THRESHOLD,
                key,
                f"{server.name}: {label} at {value:.0f}%",
                f"{label} usage on {server.name} is {value:.1f}% (threshold {threshold}%).",
                server=server,
            )
    _resolve_cleared(Alert.Kind.RESOURCE_THRESHOLD, flagged)
    return flagged


@shared_task
def check_agent_disconnected() -> list[str]:
    """Flag servers whose status has flipped to offline. The open Alert row is
    the memory of the flip: one notification per disconnect, cleared when the
    server is no longer offline."""
    flagged = []
    # Already reported as "no heartbeat": don't notify a second time for the same outage.
    already_stale = set(
        Alert.objects.filter(kind=Alert.Kind.SERVER_STALE, resolved_at__isnull=True).values_list(
            "key", flat=True
        )
    )
    # A server with no credentials was disconnected on purpose by an admin: not an incident.
    offline = Server.objects.filter(status=Server.Status.OFFLINE).exclude(auth_token_hash="")
    for server in offline:
        key = str(server.id)
        if key in already_stale:
            continue
        flagged.append(key)
        last_seen = (
            f"last seen {server.last_seen_at:%Y-%m-%d %H:%M:%S} UTC"
            if server.last_seen_at
            else "never seen"
        )
        _open_alert(
            Alert.Kind.AGENT_DISCONNECTED,
            key,
            f"{server.name}: agent disconnected",
            f"The agent on {server.name} is offline ({last_seen}).",
            server=server,
        )
    _resolve_cleared(Alert.Kind.AGENT_DISCONNECTED, flagged)
    return flagged


@shared_task
def check_site_health() -> list[str]:
    """Flag managed containers that stopped or report an unhealthy Docker healthcheck.

    Only sites on an online server are judged: when the server itself is down that is
    already one alert, not one per container. Keys are "<site id>".
    """
    window = timedelta(hours=_setting("ALERTS_SITE_DOWN_WINDOW_HOURS"))
    recent = timezone.now() - window
    sites = Site.objects.filter(server__status=Server.Status.ONLINE).select_related("server")

    down, unhealthy = [], []
    for site in sites:
        key = str(site.pk)
        name = site.display_name or site.container_name
        if site.status == Site.Status.INACTIVE:
            if site.last_seen_at and site.last_seen_at >= recent:
                down.append(key)
                _open_alert(
                    Alert.Kind.SITE_DOWN,
                    key,
                    f"{name}: container stopped",
                    f"{name} on {site.server.name} is not running.",
                    server=site.server,
                    site=site,
                )
        elif site.health == "unhealthy":
            unhealthy.append(key)
            _open_alert(
                Alert.Kind.SITE_UNHEALTHY,
                key,
                f"{name}: unhealthy",
                f"The Docker healthcheck of {name} on {site.server.name} is failing.",
                server=site.server,
                site=site,
            )

    # Sites on an offline server keep their alert open (state unknown, not recovered).
    unknown = [
        str(pk) for pk in Site.objects.exclude(server__status=Server.Status.ONLINE).values_list("pk", flat=True)
    ]
    # A stopped container that simply aged out of the window did not "recover".
    running = {str(pk) for pk in sites.filter(status=Site.Status.ACTIVE).values_list("pk", flat=True)}
    open_down = Alert.objects.filter(kind=Alert.Kind.SITE_DOWN, resolved_at__isnull=True).values_list("key", flat=True)
    aged_out = [key for key in open_down if key not in running and key not in down]
    _resolve_cleared(Alert.Kind.SITE_DOWN, down + unknown, quiet_keys=aged_out)
    _resolve_cleared(Alert.Kind.SITE_UNHEALTHY, unhealthy + unknown)
    return down + unhealthy


@shared_task
def check_site_http() -> list[str]:
    """Flag sites whose public address (https://<domain>/) does not answer. Keys are hostnames."""
    flagged = []
    seen = set()
    for site in Site.objects.filter(status=Site.Status.ACTIVE).exclude(domain="").select_related("server"):
        hostname = site.domain
        if hostname in seen:
            continue
        seen.add(hostname)
        reason = services.check_http(hostname)
        if reason is None:
            continue
        flagged.append(hostname)
        _open_alert(
            Alert.Kind.SITE_HTTP,
            hostname,
            f"{hostname}: not responding",
            f"https://{hostname}/ is failing: {reason}.",
            server=site.server,
            site=site,
        )
    _resolve_cleared(Alert.Kind.SITE_HTTP, flagged)
    return flagged
