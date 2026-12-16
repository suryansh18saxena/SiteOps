"""
SiteOps agent.

Runs on each managed server. Connects *out* to the control plane over a WebSocket
(no inbound port needed), registers, and then concurrently:

  - sends a ``heartbeat`` with host metrics (psutil) and per-container metrics
    (docker one-shot stats) every ~15s
  - reports every running container, then start/stop/die events from the local
    Docker event stream, as ``docker_event`` messages. Nothing has to be changed on
    the containers; ``siteops.managed=false`` hides one from SiteOps
  - executes the allowlisted commands the control plane sends and answers each
    with a ``command_result`` echoing the ``request_id``

Message envelope, both directions (see CONTRACTS.md):

    {"type": "<message_type>", "request_id": "<uuid, optional>", "payload": {...}}

Security model
--------------
* The command set is a fixed allowlist (``COMMAND_TYPES``). There is no generic
  "run this" command.
* Every external process is started from a fixed argument list with
  ``asyncio.create_subprocess_exec`` -- never through a shell, never from a string
  built out of control-plane input. Values that end up in an argv (container name,
  compose project, image tag) are additionally validated against strict patterns.
* The emergency terminal is the one deliberate exception to "no arbitrary
  commands": it forks a login shell on a PTY. ``terminal_input`` bytes are only
  ever ``os.write``-n to that PTY's master fd; they are never evaluated, formatted
  into a command line, or passed to a shell by the agent itself.

Configuration (environment variables, all optional except the URL and one token):

    SITEOPS_URL                 ws(s):// URL of the control plane's agent endpoint
    SITEOPS_ENROLLMENT_TOKEN    single-use enrollment token from "Add Server"
    SITEOPS_AUTH_TOKEN          long-lived auth token (normally stored in the state
                                file after enrollment rather than set by hand)
    SITEOPS_STATE_DIR           where the auth token is persisted
                                (default /var/lib/siteops-agent)
    SITEOPS_HEARTBEAT_INTERVAL  seconds between heartbeats (default 15)
    SITEOPS_MANAGED_ONLY        "0" (default) = report and act on every container
                                except those labelled siteops.managed=false;
                                "1" = only containers / compose projects labelled
                                siteops.managed=true
    SITEOPS_NGINX_CONTAINER     run nginx_reload inside this container. Default: the
                                nginx container publishing port 80/443, else the host
    SITEOPS_TERMINAL_ENABLED    "0" disables the emergency terminal entirely
    SITEOPS_TERMINAL_SHELL      shell for the emergency terminal (default: bash/sh)
    SITEOPS_LOG_FOLLOW_SECONDS  how long a live log tail keeps streaming after the
                                last get_logs for that container (default 600)

Enrollment: until the agent holds an auth token it registers with the enrollment
token (``payload.token_type == "enrollment"``). If the control plane answers with a
``registered`` message whose payload carries ``auth_token``, the agent persists it
(mode 0600) and uses it for every later connection.

Rollback convention: ``rollback`` re-runs ``docker compose pull`` + ``up -d`` for
the project with ``SITEOPS_TAG``, ``IMAGE_TAG`` and ``TAG`` set to ``target_tag``, so
the compose file should reference its image as e.g. ``image: app:${IMAGE_TAG:-latest}``.
A project whose images don't use the tag is refused rather than reported as rolled back.
"""

from __future__ import annotations

import argparse
import asyncio
import codecs
import errno
import fcntl
import hashlib
import json
import logging
import os
import pty
import random
import re
import shutil
import signal
import socket
import struct
import sys
import termios
import threading
import time
import warnings
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

__version__ = "0.2.0"

logger = logging.getLogger("siteops.agent")

MANAGED_LABEL = "siteops.managed"
DOCKER_EVENTS = ("start", "stop", "die")
# Labels sent to the control plane. Others stay on the server: on containers that were
# never set up for SiteOps they can hold anything (Traefik password hashes, for one).
REPORTED_LABEL_PREFIXES = ("siteops.", "com.docker.compose.")
# `docker compose run` containers: one-off tasks, never a site.
ONEOFF_LABEL = "com.docker.compose.oneoff"
# A new container without an "always"/"unless-stopped" restart policy is reported once it
# has run this long, so migrations and other short jobs don't show up as crashed sites.
START_SETTLE_SECONDS = 30.0

# The only message types the control plane may send that cause the agent to act.
COMMAND_TYPES = (
    "restart_container",
    "compose_pull_up",
    "nginx_reload",
    "rollback",
    "get_logs",
    "open_terminal",
    "terminal_input",
    "close_terminal",
)

# Strict patterns for anything that ends up in an argv or a Docker API call.
CONTAINER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
COMPOSE_PROJECT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
IMAGE_TAG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
# Compose: `The \"FOO\" variable is not set. Defaulting to a blank string.`
UNSET_VARIABLE_RE = re.compile(r'The \\?"?([A-Za-z_][A-Za-z0-9_]*)\\?"? variable is not set')

# Attributes Docker puts next to the labels in an event's Actor.Attributes.
_NON_LABEL_ATTRIBUTES = frozenset(
    {"name", "image", "exitCode", "signal", "execID", "execDuration", "containerExitCode"}
)

MAX_MESSAGE_BYTES = 1024 * 1024
MAX_OUTPUT_CHARS = 64 * 1024
MAX_LOG_LINES = 5000
MAX_LOG_SCAN_LINES = 20000
MAX_LOG_LINE_CHARS = 8 * 1024
MAX_LOG_TOTAL_CHARS = 768 * 1024
MAX_LOG_FOLLOWERS = 8
MAX_TERMINALS = 4
MAX_TERMINAL_INPUT_BYTES = 64 * 1024
MAX_TERMINAL_WRITE_BACKLOG = 1024 * 1024
COMPOSE_TIMEOUT = 600
NGINX_TIMEOUT = 30
RESTART_TIMEOUT = 10
# Container stats must never hold up a heartbeat for long: the whole collection is
# abandoned (containers: []) after CONTAINER_COLLECT_TIMEOUT.
CONTAINER_STATS_TIMEOUT = 6.0
CONTAINER_COLLECT_TIMEOUT = 8.0
CONTAINER_STATS_WORKERS = 8
MAX_REPORTED_CONTAINERS = 200


# Close codes the control plane uses when it won't accept this agent any more:
# 4401 bad/revoked credentials, 4403 disconnected/removed by an admin.
REJECTED_CLOSE_CODES = (4401, 4403)
REJECTED_RETRY_SECONDS = 300.0


def close_code_of(exc: BaseException) -> Optional[int]:
    """WebSocket close code carried by a websockets ConnectionClosed error, if any."""
    rcvd = getattr(exc, "rcvd", None)
    code = getattr(rcvd, "code", None) if rcvd is not None else getattr(exc, "code", None)
    return code if isinstance(code, int) else None


class CommandError(Exception):
    """A command failed in an expected way; the message is safe to send back."""


# --------------------------------------------------------------------------
# configuration / persisted state
# --------------------------------------------------------------------------


def _env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


@dataclass
class Config:
    url: str
    enrollment_token: str = ""
    auth_token: str = ""
    hostname: str = field(default_factory=socket.gethostname)
    state_dir: str = "/var/lib/siteops-agent"
    heartbeat_interval: float = 15.0
    backoff_initial: float = 1.0
    backoff_max: float = 60.0
    managed_only: bool = False
    nginx_container: str = ""
    terminal_enabled: bool = True
    terminal_shell: str = ""
    log_follow_seconds: float = 600.0
    docker_retry_interval: float = 30.0

    @classmethod
    def from_env(cls, argv: Optional[List[str]] = None) -> "Config":
        parser = argparse.ArgumentParser(description="SiteOps agent")
        parser.add_argument("--url", default=os.environ.get("SITEOPS_URL", ""))
        parser.add_argument("--state-dir", default=os.environ.get("SITEOPS_STATE_DIR", "/var/lib/siteops-agent"))
        args = parser.parse_args(argv)
        # Tokens are read from the environment only, so they never show up in `ps`.
        return cls(
            url=args.url,
            enrollment_token=os.environ.get("SITEOPS_ENROLLMENT_TOKEN", ""),
            auth_token=os.environ.get("SITEOPS_AUTH_TOKEN", ""),
            state_dir=args.state_dir,
            heartbeat_interval=_env_float("SITEOPS_HEARTBEAT_INTERVAL", 15.0),
            managed_only=_env_bool("SITEOPS_MANAGED_ONLY", False),
            nginx_container=os.environ.get("SITEOPS_NGINX_CONTAINER", ""),
            terminal_enabled=_env_bool("SITEOPS_TERMINAL_ENABLED", True),
            terminal_shell=os.environ.get("SITEOPS_TERMINAL_SHELL", ""),
            log_follow_seconds=_env_float("SITEOPS_LOG_FOLLOW_SECONDS", 600.0),
        )

    def validate(self) -> None:
        if not re.match(r"^wss?://", self.url or ""):
            raise ValueError("control-plane URL must start with ws:// or wss:// (set SITEOPS_URL)")
        if self.url.startswith("ws://"):
            logger.warning("control-plane URL is not TLS (ws://) -- tokens and terminal I/O travel in clear text")


def _token_fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class TokenStore:
    """Persists the long-lived auth token (mode 0600) between restarts.

    The stored token is tied to the fingerprint of the enrollment token it was
    obtained with, so re-enrolling a server with a fresh enrollment token makes
    the agent drop the stale auth token instead of retrying it forever.
    """

    def __init__(self, state_dir: str):
        self.path = os.path.join(state_dir, "state.json")

    def load(self, enrollment_token: str = "") -> str:
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return ""
        if not isinstance(data, dict):
            return ""
        token = data.get("auth_token")
        if not isinstance(token, str) or not token:
            return ""
        stored_fp = data.get("enrollment_fingerprint") or ""
        if enrollment_token and stored_fp and stored_fp != _token_fingerprint(enrollment_token):
            return ""
        return token

    def save(self, auth_token: str, enrollment_token: str = "") -> None:
        directory = os.path.dirname(self.path)
        os.makedirs(directory, mode=0o700, exist_ok=True)
        data = {
            "auth_token": auth_token,
            "enrollment_fingerprint": _token_fingerprint(enrollment_token) if enrollment_token else "",
        }
        tmp_path = self.path + ".tmp"
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp_path, self.path)


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def collect_metrics() -> Dict[str, float]:
    """The three core host metrics: {cpu_pct, mem_pct, disk_pct}."""
    import psutil

    return {
        "cpu_pct": float(psutil.cpu_percent(interval=None)),
        "mem_pct": float(psutil.virtual_memory().percent),
        "disk_pct": float(psutil.disk_usage("/").percent),
    }


# Interfaces that are not physical/primary NICs: loopback, plus the virtual interfaces
# Docker creates (bridges and veth pairs) whose traffic is already counted on the
# real NIC -- summing them too would double/triple count container traffic.
_VIRTUAL_NIC_RE = re.compile(r"^(lo\d*|docker\d*|veth.*|br-.*)$")


def _num(value: Any) -> Optional[float]:
    """A finite float, or None for anything that isn't a real number (bools included)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    if value != value or value in (float("inf"), float("-inf")):
        return None
    return value


def _round(value: Optional[float], digits: int = 2) -> Optional[float]:
    return None if value is None else round(value, digits)


def compute_rate(previous: Optional[float], current: Optional[float], elapsed: Optional[float]) -> Optional[float]:
    """Per-second rate between two cumulative counter readings.

    None when there is no previous reading (first sample), no elapsed time, or the
    counter went backwards (reset / wrap / interface went away).
    """
    previous, current, elapsed = _num(previous), _num(current), _num(elapsed)
    if previous is None or current is None or elapsed is None or elapsed <= 0:
        return None
    delta = current - previous
    if delta < 0:
        return None
    return round(delta / elapsed, 2)


def docker_cpu_pct(cpu_delta: Any, system_delta: Any, online_cpus: Any) -> Optional[float]:
    """The `docker stats` CPU formula: cpu_delta / system_delta * online_cpus * 100."""
    cpu_delta, system_delta, online = _num(cpu_delta), _num(system_delta), _num(online_cpus)
    if cpu_delta is None or system_delta is None or system_delta <= 0 or cpu_delta < 0:
        return None
    if online is None or online <= 0:
        online = 1.0
    return round(cpu_delta / system_delta * online * 100.0, 2)


class HostSampler:
    """Builds the host part of the heartbeat payload.

    Keeps the previous network/disk counters in memory so ``*_bps`` rates can be
    computed from the delta between consecutive heartbeats (None on the first one).
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._previous: Optional[Dict[str, Any]] = None

    @staticmethod
    def _net_counters() -> Tuple[Optional[float], Optional[float]]:
        import psutil

        rx = tx = 0.0
        for name, counters in (psutil.net_io_counters(pernic=True) or {}).items():
            if _VIRTUAL_NIC_RE.match(name):
                continue
            rx += counters.bytes_recv
            tx += counters.bytes_sent
        return rx, tx

    @staticmethod
    def _disk_counters() -> Tuple[Optional[float], Optional[float]]:
        import psutil

        counters = psutil.disk_io_counters()
        if counters is None:  # e.g. no /proc/diskstats inside some containers
            return None, None
        return float(counters.read_bytes), float(counters.write_bytes)

    def sample(self) -> Dict[str, Any]:
        """Blocking; run it off the event loop. The three core keys must succeed
        (as before); every extra metric degrades to None on its own."""
        import psutil

        metrics: Dict[str, Any] = dict(collect_metrics())

        def attempt(fn: Callable[[], Any], default: Any) -> Any:
            try:
                return fn()
            except Exception as exc:
                logger.debug("metric collection failed: %s: %s", type(exc).__name__, exc)
                return default

        load = attempt(os.getloadavg, (None, None, None))
        metrics["load1"], metrics["load5"], metrics["load15"] = (_round(_num(v)) for v in load)

        memory = attempt(psutil.virtual_memory, None)
        # "used" here matches how psutil computes mem_pct: total - available.
        metrics["mem_total_bytes"] = float(memory.total) if memory else None
        metrics["mem_used_bytes"] = float(memory.total - memory.available) if memory else None

        disk = attempt(lambda: psutil.disk_usage("/"), None)
        metrics["disk_total_bytes"] = float(disk.total) if disk else None
        metrics["disk_used_bytes"] = float(disk.used) if disk else None

        now = self._clock()
        net_rx, net_tx = attempt(self._net_counters, (None, None))
        disk_read, disk_write = attempt(self._disk_counters, (None, None))
        current = {"t": now, "net_rx": net_rx, "net_tx": net_tx, "disk_read": disk_read, "disk_write": disk_write}
        previous = self._previous or {}
        elapsed = now - previous["t"] if previous else None
        for key in ("net_rx", "net_tx", "disk_read", "disk_write"):
            metrics["%s_bps" % key] = compute_rate(previous.get(key), current[key], elapsed)
        self._previous = current

        metrics["uptime_s"] = attempt(lambda: round(max(0.0, time.time() - psutil.boot_time()), 1), None)
        metrics["cpu_count"] = attempt(lambda: psutil.cpu_count(logical=True), None)
        return metrics


def _run_bounded(fn: Callable[[Any], Any], items: List[Any], workers: int, timeout: float) -> List[Any]:
    """Run ``fn`` over ``items`` on a few daemon threads; give up after ``timeout``.

    Returns one result per item, None for items that failed or did not finish in
    time. Daemon threads (not a ThreadPoolExecutor) so a Docker call that hangs can
    never hold up the agent's shutdown.
    """
    results: List[Any] = [None] * len(items)
    if not items:
        return results
    lock = threading.Lock()
    pending = list(range(len(items)))

    def worker() -> None:
        while True:
            with lock:
                if not pending:
                    return
                index = pending.pop()
            try:
                results[index] = fn(items[index])
            except Exception as exc:
                logger.debug("container stats failed: %s: %s", type(exc).__name__, exc)

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(max(1, min(workers, len(items))))]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + timeout
    for thread in threads:
        thread.join(max(0.0, deadline - time.monotonic()))
    return list(results)


def _str_or_none(value: Any, limit: int = 255) -> Optional[str]:
    return value[:limit] if isinstance(value, str) else None


def _dig(data: Any, *keys: str) -> Any:
    for key in keys:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


class ContainerSampler:
    """Builds the ``containers`` list of the heartbeat payload (blocking).

    Uses one-shot (non-streaming) stats, so Docker answers immediately instead of
    waiting ~1-2s for a second sample. One-shot stats carry no ``precpu_stats``,
    so CPU % and network rates are computed against the previous heartbeat's
    reading for the same container, kept in memory here.
    """

    def __init__(self, managed_only: bool = False, clock: Callable[[], float] = time.monotonic):
        self.managed_only = managed_only
        self._clock = clock
        self._previous: Dict[str, Dict[str, Any]] = {}

    def fetch_stats(self, container: Any) -> Tuple[float, Any]:
        try:
            from docker.errors import InvalidVersion
        except ImportError:  # pragma: no cover - docker is a hard requirement
            InvalidVersion = ()  # type: ignore[assignment]
        try:
            stats = container.stats(stream=False, one_shot=True)
        except InvalidVersion:  # Docker API < 1.41: no one-shot, ~2s per call
            stats = container.stats(stream=False)
        return self._clock(), stats

    def collect(self, client: Any, timeout: float = CONTAINER_STATS_TIMEOUT) -> List[Dict[str, Any]]:
        filters = {"label": "%s=true" % MANAGED_LABEL} if self.managed_only else {}
        containers = list(client.containers.list(all=True, filters=filters, ignore_removed=True))
        containers = [c for c in containers if _in_scope(getattr(c, "labels", None), self.managed_only)]
        containers = containers[:MAX_REPORTED_CONTAINERS]
        running = [c for c in containers if getattr(c, "status", None) == "running"]
        fetched = _run_bounded(self.fetch_stats, running, CONTAINER_STATS_WORKERS, timeout)
        stats_by_id = {id(c): result for c, result in zip(running, fetched)}

        entries = []
        seen = set()
        for container in containers:
            container_id = _str_or_none(getattr(container, "id", None), 128) or ""
            seen.add(container_id)
            result = stats_by_id.get(id(container))
            sampled_at, stats = result if result is not None else (None, None)
            entries.append(self.entry(container, container_id, stats, sampled_at))
        # Forget containers that went away so their state doesn't grow forever.
        for gone in set(self._previous) - seen:
            del self._previous[gone]
        return entries

    def entry(self, container: Any, container_id: str, stats: Any, sampled_at: Optional[float]) -> Dict[str, Any]:
        attrs = getattr(container, "attrs", None)
        attrs = attrs if isinstance(attrs, dict) else {}
        restart_count = attrs.get("RestartCount")
        entry: Dict[str, Any] = {
            "name": _str_or_none(getattr(container, "name", None)) or "",
            "id": container_id,
            "status": _str_or_none(getattr(container, "status", None), 32),
            "health": _str_or_none(_dig(attrs, "State", "Health", "Status"), 32),
            "restart_count": restart_count if isinstance(restart_count, int) and not isinstance(restart_count, bool) else None,
            "cpu_pct": None,
            "mem_bytes": None,
            "mem_limit_bytes": None,
            "mem_pct": None,
            "net_rx_bps": None,
            "net_tx_bps": None,
        }
        if not isinstance(stats, dict) or sampled_at is None:
            self._previous.pop(container_id, None)
            return entry

        cpu_total = _num(_dig(stats, "cpu_stats", "cpu_usage", "total_usage"))
        system_total = _num(_dig(stats, "cpu_stats", "system_cpu_usage"))
        online = _num(_dig(stats, "cpu_stats", "online_cpus"))
        if not online:
            percpu = _dig(stats, "cpu_stats", "cpu_usage", "percpu_usage")
            online = float(len(percpu)) if isinstance(percpu, list) and percpu else None

        rx = tx = None
        networks = stats.get("networks")
        if isinstance(networks, dict):
            rx_values = [_num(_dig(n, "rx_bytes")) for n in networks.values()]
            tx_values = [_num(_dig(n, "tx_bytes")) for n in networks.values()]
            rx = sum(v for v in rx_values if v is not None) if any(v is not None for v in rx_values) else None
            tx = sum(v for v in tx_values if v is not None) if any(v is not None for v in tx_values) else None

        previous = self._previous.get(container_id)
        if previous is not None:
            cpu_delta = None if cpu_total is None or previous["cpu"] is None else cpu_total - previous["cpu"]
            system_delta = None if system_total is None or previous["sys"] is None else system_total - previous["sys"]
            elapsed = sampled_at - previous["t"]
            entry["net_rx_bps"] = compute_rate(previous["rx"], rx, elapsed)
            entry["net_tx_bps"] = compute_rate(previous["tx"], tx, elapsed)
        else:
            # Non-one-shot stats (old Docker API) carry their own previous sample.
            pre_cpu = _num(_dig(stats, "precpu_stats", "cpu_usage", "total_usage"))
            pre_sys = _num(_dig(stats, "precpu_stats", "system_cpu_usage"))
            cpu_delta = None if cpu_total is None or not pre_sys or pre_cpu is None else cpu_total - pre_cpu
            system_delta = None if system_total is None or not pre_sys else system_total - pre_sys
        entry["cpu_pct"] = docker_cpu_pct(cpu_delta, system_delta, online)

        usage = _num(_dig(stats, "memory_stats", "usage"))
        if usage is not None:
            # Same as the docker CLI: don't count reclaimable page cache.
            inactive = _num(_dig(stats, "memory_stats", "stats", "inactive_file"))  # cgroup v2
            if inactive is None:
                inactive = _num(_dig(stats, "memory_stats", "stats", "total_inactive_file"))  # cgroup v1
            used = usage - inactive if inactive is not None and inactive < usage else usage
            limit = _num(_dig(stats, "memory_stats", "limit"))
            entry["mem_bytes"] = used
            entry["mem_limit_bytes"] = limit
            entry["mem_pct"] = round(used / limit * 100.0, 2) if limit else None

        self._previous[container_id] = {"t": sampled_at, "cpu": cpu_total, "sys": system_total, "rx": rx, "tx": tx}
        return entry


def docker_event_payload(event: Any, managed_only: bool = False) -> Optional[Dict[str, Any]]:
    """Turn a raw Docker event into a ``docker_event`` payload.

    Returns None for anything that isn't a start/stop/die of a container SiteOps
    reports (see ``_in_scope``).
    """
    if not isinstance(event, dict):
        return None
    if event.get("Type", "container") != "container":
        return None
    action = event.get("Action") or event.get("status")
    if action not in DOCKER_EVENTS:
        return None
    actor = event.get("Actor") or {}
    attributes = actor.get("Attributes") or {}
    labels = {k: v for k, v in attributes.items() if k not in _NON_LABEL_ATTRIBUTES}
    if not _in_scope(labels, managed_only) or _is_oneoff(labels):
        return None
    return {
        "event": action,
        "container_id": actor.get("ID") or event.get("id") or "",
        "container_name": attributes.get("name", ""),
        "labels": _reported_labels(labels),
        "image": attributes.get("image", ""),
    }


def _managed_label(labels: Optional[Dict[str, str]]) -> str:
    return str((labels or {}).get(MANAGED_LABEL, "")).strip().lower()


def _in_scope(labels: Optional[Dict[str, str]], managed_only: bool) -> bool:
    """Whether SiteOps reports and may act on a container with these labels."""
    value = _managed_label(labels)
    return value == "true" if managed_only else value != "false"


def _is_oneoff(labels: Optional[Dict[str, str]]) -> bool:
    return str((labels or {}).get(ONEOFF_LABEL, "")).lower() == "true"


def _reported_labels(labels: Dict[str, str]) -> Dict[str, str]:
    return {k: v for k, v in labels.items() if k.startswith(REPORTED_LABEL_PREFIXES)}


def _publishes_web_port(container: Any) -> bool:
    """Whether a container publishes port 80 or 443 on the host."""
    ports = _dig(getattr(container, "attrs", None), "NetworkSettings", "Ports")
    if not isinstance(ports, dict):
        return False
    return any(
        str(binding.get("HostPort")) in ("80", "443")
        for bindings in ports.values()
        for binding in (bindings or [])
        if isinstance(binding, dict)
    )


def _parse_compose_config(text: str) -> Dict[str, Any]:
    """The services in `docker compose config --format json` output (warnings may precede it)."""
    start = 0 if text.startswith("{") else text.find("\n{") + 1
    try:
        services = json.JSONDecoder().raw_decode(text[start:])[0]["services"]
    except (ValueError, KeyError, TypeError):
        raise CommandError("could not read this project's compose configuration")
    return services if isinstance(services, dict) else {}


def _must_pull(service: Dict[str, Any]) -> bool:
    """False for images built on this server: no registry has them, so a pull only fails."""
    return not (service.get("build") and "/" not in str(service.get("image") or ""))


def _tail_text(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return "...[truncated]...\n" + text[-limit:]


def _require_str(payload: Dict[str, Any], key: str, pattern: "re.Pattern[str]") -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not pattern.match(value):
        raise CommandError("invalid or missing '%s'" % key)
    return value


def _clamp_dimension(value: Any, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(1, min(number, 1000))


async def run_process(
    argv: List[str],
    timeout: float,
    env: Optional[Dict[str, str]] = None,
    cwd: Optional[str] = None,
) -> Tuple[int, str]:
    """Run a fixed argument list (no shell) and return (returncode, combined output)."""
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env=env,
        cwd=cwd,
    )
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise CommandError("%s timed out after %ss" % (argv[0], int(timeout)))
    except asyncio.CancelledError:
        proc.kill()
        raise
    return proc.returncode or 0, (stdout or b"").decode("utf-8", "replace")


# --------------------------------------------------------------------------
# emergency terminal
# --------------------------------------------------------------------------


class TerminalSession:
    """One shell on a PTY. Input goes to the PTY master fd and nowhere else."""

    def __init__(self, session_id: str, pid: int, fd: int):
        self.session_id = session_id
        self.pid = pid
        self.fd = fd
        self.output: "asyncio.Queue[Optional[bytes]]" = asyncio.Queue()
        self.pump_task: Optional["asyncio.Task[None]"] = None
        self.reading = False
        self.closed = False
        self.write_backlog = bytearray()
        self.writing = False


class TerminalManager:
    """Opens/feeds/closes PTY shells and relays their output as terminal_data."""

    READ_SIZE = 65536
    PAUSE_AT = 64  # queued chunks before we stop reading from the PTY
    RESUME_AT = 16

    def __init__(self, send: Callable[..., Awaitable[None]], shell: str = ""):
        self._send = send
        self._shell = shell
        self.sessions: Dict[str, TerminalSession] = {}

    # -- lifecycle ---------------------------------------------------------

    def _resolve_shell(self) -> str:
        candidates = [self._shell] if self._shell else ["/bin/bash", "/bin/sh"]
        for candidate in candidates:
            if candidate and os.path.isabs(candidate) and os.access(candidate, os.X_OK):
                return candidate
        raise CommandError("no usable shell for the terminal")

    def open(self, session_id: str, cols: int = 80, rows: int = 24) -> None:
        if session_id in self.sessions:
            raise CommandError("terminal session already open")
        if len(self.sessions) >= MAX_TERMINALS:
            raise CommandError("too many open terminal sessions")

        shell = self._resolve_shell()
        home = os.path.expanduser("~")
        if not os.path.isdir(home):
            home = "/"
        # Everything the child needs is prepared before fork(); the child only
        # chdir()s and exec()s. The shell gets a minimal environment -- notably
        # *not* the agent's own, which carries its tokens.
        argv = [shell, "-l"]
        env = {
            "TERM": "xterm-256color",
            "HOME": home,
            "SHELL": shell,
            "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "LANG": os.environ.get("LANG", "C.UTF-8"),
            "USER": os.environ.get("USER", "root"),
            "LOGNAME": os.environ.get("LOGNAME", os.environ.get("USER", "root")),
        }

        with warnings.catch_warnings():
            # The agent has worker threads, so CPython warns about fork(). The
            # child below does nothing but chdir() + execve(), which is safe.
            warnings.simplefilter("ignore", DeprecationWarning)
            pid, fd = pty.fork()
        if pid == 0:  # child: new session, PTY slave is its controlling tty
            try:
                os.chdir(home)
                os.execve(shell, argv, env)
            finally:
                os._exit(127)

        os.set_blocking(fd, False)
        session = TerminalSession(session_id, pid, fd)
        self.sessions[session_id] = session
        self.resize(session, cols, rows)
        loop = asyncio.get_running_loop()
        loop.add_reader(fd, self._on_readable, session)
        session.reading = True
        session.pump_task = loop.create_task(self._pump(session))
        logger.info("terminal session %s opened (pid %s)", session_id, pid)

    def resize(self, session: TerminalSession, cols: int, rows: int) -> None:
        try:
            fcntl.ioctl(session.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        except OSError:
            pass

    def get(self, session_id: str) -> TerminalSession:
        session = self.sessions.get(session_id)
        if session is None or session.closed:
            raise CommandError("unknown terminal session")
        return session

    # -- input: bytes go to the PTY master, nothing else -------------------

    def write(self, session: TerminalSession, data: bytes) -> None:
        if not data:
            return
        if len(session.write_backlog) + len(data) > MAX_TERMINAL_WRITE_BACKLOG:
            raise CommandError("terminal input backlog is full")
        session.write_backlog.extend(data)
        self._flush(session)

    def _flush(self, session: TerminalSession) -> None:
        loop = asyncio.get_running_loop()
        try:
            while session.write_backlog and not session.closed:
                written = os.write(session.fd, bytes(session.write_backlog[:4096]))
                del session.write_backlog[:written]
        except BlockingIOError:
            pass
        except OSError:
            session.write_backlog.clear()
        if session.write_backlog and not session.closed:
            if not session.writing:
                loop.add_writer(session.fd, self._flush, session)
                session.writing = True
        elif session.writing:
            loop.remove_writer(session.fd)
            session.writing = False

    # -- output ------------------------------------------------------------

    def _on_readable(self, session: TerminalSession) -> None:
        try:
            data = os.read(session.fd, self.READ_SIZE)
        except BlockingIOError:
            return
        except OSError as exc:  # EIO == the shell went away
            if exc.errno not in (errno.EIO, errno.EBADF):
                logger.warning("terminal %s read error: %s", session.session_id, exc)
            data = b""
        if not data:
            self._stop_reading(session)
            session.output.put_nowait(None)
            return
        session.output.put_nowait(data)
        if session.output.qsize() >= self.PAUSE_AT:
            self._stop_reading(session)  # backpressure; _pump resumes us

    def _stop_reading(self, session: TerminalSession) -> None:
        if session.reading:
            asyncio.get_running_loop().remove_reader(session.fd)
            session.reading = False

    async def _pump(self, session: TerminalSession) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        try:
            while True:
                chunk = await session.output.get()
                if chunk is None:
                    break
                text = decoder.decode(chunk)
                if text:
                    await self._send("terminal_data", {"session_id": session.session_id, "data": text})
                if not session.reading and not session.closed and session.output.qsize() <= self.RESUME_AT:
                    asyncio.get_running_loop().add_reader(session.fd, self._on_readable, session)
                    session.reading = True
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # connection went away mid-send
            logger.debug("terminal %s pump stopped: %s", session.session_id, exc)
            self._teardown(session)
            return
        # The shell exited on its own: tell the control plane, then clean up.
        exit_code = self._teardown(session)
        try:
            await self._send(
                "terminal_data",
                {"session_id": session.session_id, "data": "", "closed": True, "exit_code": exit_code},
            )
        except Exception:
            pass

    # -- teardown ----------------------------------------------------------

    def _teardown(self, session: TerminalSession) -> Optional[int]:
        """Release the PTY and make sure the shell is gone. Idempotent."""
        if session.closed:
            return None
        session.closed = True
        self.sessions.pop(session.session_id, None)
        loop = asyncio.get_running_loop()
        self._stop_reading(session)
        if session.writing:
            loop.remove_writer(session.fd)
            session.writing = False
        try:
            os.killpg(session.pid, signal.SIGHUP)
        except OSError:
            pass
        try:
            os.close(session.fd)
        except OSError:
            pass
        exit_code = self._reap(session.pid)
        if exit_code is None:
            threading.Thread(target=self._reap_hard, args=(session.pid,), daemon=True).start()
        logger.info("terminal session %s closed", session.session_id)
        return exit_code

    @staticmethod
    def _reap(pid: int) -> Optional[int]:
        try:
            done, status = os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            return -1
        if done == 0:
            return None
        if os.WIFEXITED(status):
            return os.WEXITSTATUS(status)
        if os.WIFSIGNALED(status):
            return -os.WTERMSIG(status)
        return -1

    @classmethod
    def _reap_hard(cls, pid: int) -> None:
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if cls._reap(pid) is not None:
                return
            time.sleep(0.05)
        try:
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            os.waitpid(pid, 0)
        except OSError:
            pass

    def close(self, session_id: str) -> None:
        session = self.sessions.get(session_id)
        if session is None:
            return
        if session.pump_task is not None:
            session.pump_task.cancel()
        self._teardown(session)

    def close_all(self) -> None:
        for session_id in list(self.sessions):
            self.close(session_id)


# --------------------------------------------------------------------------
# live log tail
# --------------------------------------------------------------------------


class LogFollower:
    def __init__(self, container: str):
        self.container = container
        self.stream: Any = None
        self.task: Optional["asyncio.Task[None]"] = None
        self.expires_at = 0.0


# --------------------------------------------------------------------------
# the agent
# --------------------------------------------------------------------------


class Agent:
    def __init__(
        self,
        config: Config,
        docker_client: Any = None,
        connect: Optional[Callable[[str], Any]] = None,
        token_store: Optional[TokenStore] = None,
    ):
        self.config = config
        self._docker = docker_client
        self._connect = connect
        self.token_store = token_store or TokenStore(config.state_dir)
        self.auth_token = config.auth_token or self.token_store.load(config.enrollment_token)
        self._ws: Any = None
        self.terminals = TerminalManager(self.send, shell=config.terminal_shell)
        self._log_followers: Dict[str, LogFollower] = {}
        self._command_tasks: "set[asyncio.Task[None]]" = set()
        self._compose_locks: Dict[str, asyncio.Lock] = {}
        self._registered = False
        self._announced: "set[str]" = set()  # ids of containers reported as started
        self._settling: "set[asyncio.Task[None]]" = set()
        self.run_process = run_process  # swappable in tests
        self.host_sampler = HostSampler()
        self.container_sampler = ContainerSampler(managed_only=config.managed_only)
        self._container_job: "Optional[asyncio.Future[List[Dict[str, Any]]]]" = None
        self._handlers: Dict[str, Callable[[Dict[str, Any]], Awaitable[Any]]] = {
            "restart_container": self.cmd_restart_container,
            "compose_pull_up": self.cmd_compose_pull_up,
            "nginx_reload": self.cmd_nginx_reload,
            "rollback": self.cmd_rollback,
            "get_logs": self.cmd_get_logs,
            "open_terminal": self.cmd_open_terminal,
            "terminal_input": self.cmd_terminal_input,
            "close_terminal": self.cmd_close_terminal,
        }
        assert set(self._handlers) == set(COMMAND_TYPES)

    # -- plumbing ----------------------------------------------------------

    @property
    def docker(self) -> Any:
        if self._docker is None:
            import docker

            self._docker = docker.from_env()
        return self._docker

    async def send(self, message_type: str, payload: Dict[str, Any], request_id: Optional[str] = None, ws: Any = None) -> None:
        target = ws if ws is not None else self._ws
        if target is None:
            raise ConnectionError("not connected to the control plane")
        message: Dict[str, Any] = {"type": message_type, "payload": payload}
        if request_id is not None:
            message["request_id"] = request_id
        await target.send(json.dumps(message))

    def register_payload(self) -> Dict[str, Any]:
        using_enrollment = not self.auth_token
        return {
            "auth_token": self.auth_token or self.config.enrollment_token,
            "hostname": self.config.hostname,
            "token_type": "enrollment" if using_enrollment else "auth",
            "agent_version": __version__,
        }

    # -- connection lifecycle ----------------------------------------------

    async def run_forever(self) -> None:
        """Connect, serve, and reconnect with exponential backoff + jitter."""
        if not (self.auth_token or self.config.enrollment_token):
            raise ValueError("no token configured (set SITEOPS_ENROLLMENT_TOKEN or SITEOPS_AUTH_TOKEN)")
        delay = self.config.backoff_initial
        while True:
            self._registered = False
            started = time.monotonic()
            close_code: Optional[int] = None
            try:
                async with self._open_connection() as ws:
                    logger.info("connected to control plane")
                    await self.run_connection(ws)
                close_code = getattr(ws, "close_code", None)
                logger.info("control plane closed the connection")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                close_code = close_code_of(exc)
                logger.warning("connection lost: %s: %s", type(exc).__name__, exc)
            if close_code in REJECTED_CLOSE_CODES:
                # Removed, disconnected or re-enrolled in SiteOps: retrying fast is pointless.
                logger.error(
                    "control plane rejected this agent (close code %s): the server was removed or "
                    "disconnected in SiteOps. Retrying in %ds; uninstall the agent or re-enroll it.",
                    close_code,
                    int(REJECTED_RETRY_SECONDS),
                )
                await asyncio.sleep(REJECTED_RETRY_SECONDS)
                delay = self.config.backoff_initial
                continue
            # A connection that stayed up for a while was healthy: start over.
            if time.monotonic() - started >= min(self.config.backoff_max, 30.0):
                delay = self.config.backoff_initial
            sleep_for = delay * random.uniform(0.5, 1.0)
            logger.info("reconnecting in %.1fs", sleep_for)
            await asyncio.sleep(sleep_for)
            delay = self.next_backoff(delay)

    def next_backoff(self, delay: float) -> float:
        return min(delay * 2, self.config.backoff_max)

    def _open_connection(self) -> Any:
        if self._connect is not None:
            return self._connect(self.config.url)
        import websockets

        return websockets.connect(
            self.config.url,
            max_size=MAX_MESSAGE_BYTES,
            open_timeout=15,
            ping_interval=20,
            ping_timeout=20,
        )

    async def run_connection(self, ws: Any) -> None:
        """Serve one established connection until it drops."""
        self._ws = ws
        await self.send("register", self.register_payload())
        tasks = [
            asyncio.ensure_future(self.heartbeat_loop()),
            asyncio.ensure_future(self.docker_event_loop()),
            asyncio.ensure_future(self.receive_loop(ws)),
        ]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            # Never leave a root shell or a log stream behind a dead connection.
            self.terminals.close_all()
            self._stop_all_log_followers()
            if self._ws is ws:
                self._ws = None
        for task in done:
            if not task.cancelled() and task.exception() is not None:
                raise task.exception()  # type: ignore[misc]

    # -- (a) heartbeat -----------------------------------------------------

    async def heartbeat_loop(self) -> None:
        try:
            collect_metrics()  # prime psutil's cpu_percent so the first reading is real
        except Exception:
            pass
        loop = asyncio.get_running_loop()
        while True:
            started = loop.time()
            try:
                metrics = await self.collect_heartbeat()
            except Exception as exc:
                logger.warning("could not collect metrics: %s", exc)
            else:
                await self.send("heartbeat", metrics)
            # Fixed cadence: collection time doesn't stretch the interval.
            await asyncio.sleep(max(0.0, self.config.heartbeat_interval - (loop.time() - started)))

    async def collect_heartbeat(self) -> Dict[str, Any]:
        """Host metrics + per-container metrics, collected concurrently off the loop."""
        host, containers = await asyncio.gather(
            asyncio.to_thread(self.host_sampler.sample),
            self.collect_container_metrics(),
        )
        host["containers"] = containers
        return host

    async def collect_container_metrics(self, timeout: float = CONTAINER_COLLECT_TIMEOUT) -> List[Dict[str, Any]]:
        """Per-container metrics, or [] if Docker is slow/unavailable. Never raises
        (except cancellation), never blocks the event loop, never takes > timeout."""
        if self._container_job is not None and not self._container_job.done():
            logger.warning("previous container stats collection still running; sending containers: []")
            return []
        job = self._run_in_daemon_thread(lambda: self.container_sampler.collect(self.docker))
        self._container_job = job
        try:
            return await asyncio.wait_for(asyncio.shield(job), timeout)
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            logger.warning("container stats timed out after %.0fs; sending containers: []", timeout)
        except Exception as exc:
            logger.warning("container stats unavailable: %s: %s", type(exc).__name__, exc)
        return []

    @staticmethod
    def _run_in_daemon_thread(fn: Callable[[], Any]) -> "asyncio.Future[Any]":
        """Like asyncio.to_thread, but on a daemon thread: a hung Docker call can't
        hold up shutdown, and abandoning it on timeout doesn't tie up the default pool."""
        loop = asyncio.get_running_loop()
        future: "asyncio.Future[Any]" = loop.create_future()

        def _settle(setter: Callable[[Any], None], value: Any) -> None:
            if not future.done():
                setter(value)

        def _run() -> None:
            try:
                result = fn()
            except BaseException as exc:  # noqa: BLE001 - handed to the awaiting coroutine
                outcome: Tuple[Callable[[Any], None], Any] = (future.set_exception, exc)
            else:
                outcome = (future.set_result, result)
            try:
                loop.call_soon_threadsafe(_settle, *outcome)
            except RuntimeError:  # loop already closed
                pass

        threading.Thread(target=_run, daemon=True, name="siteops-container-stats").start()
        # Nobody may await an abandoned job; don't let it log "exception never retrieved".
        future.add_done_callback(lambda f: f.cancelled() or f.exception())
        return future

    # -- (b) docker events -------------------------------------------------

    async def docker_event_loop(self) -> None:
        """Report running containers, then their start/stop/die; survives Docker restarts."""
        while True:
            stream: Any = None
            try:
                client = await asyncio.to_thread(lambda: self.docker)
                filters: Dict[str, Any] = {"type": "container", "event": list(DOCKER_EVENTS)}
                if self.config.managed_only:
                    filters["label"] = "%s=true" % MANAGED_LABEL
                stream = await asyncio.to_thread(lambda: client.events(decode=True, filters=filters))
                # Containers that were already running before we connected.
                await self._announce_running_containers(client)
                async for event in self._iterate_in_thread(stream):
                    payload = docker_event_payload(event, self.config.managed_only)
                    if payload is None:
                        continue
                    if payload["event"] != "start":
                        await self.send("docker_event", payload)
                    elif payload["container_id"] in self._announced or _managed_label(payload["labels"]) == "true":
                        await self._announce(payload)
                    else:
                        task = asyncio.ensure_future(self._announce_if_it_stays(client, payload))
                        self._settling.add(task)
                        task.add_done_callback(self._settling.discard)
                logger.warning("docker event stream ended")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if self._ws is None or _is_connection_error(exc):
                    raise
                logger.warning("docker event watcher error: %s: %s", type(exc).__name__, exc)
            finally:
                _close_quietly(stream)
                for task in list(self._settling):
                    task.cancel()
            await asyncio.sleep(self.config.docker_retry_interval)

    async def _announce(self, payload: Dict[str, Any]) -> None:
        self._announced.add(payload["container_id"])
        await self.send("docker_event", payload)

    async def _announce_if_it_stays(self, client: Any, payload: Dict[str, Any]) -> None:
        """Report a newly started container, unless it turns out to be a short-lived job."""

        def _running_policy() -> Optional[str]:
            """Restart policy of the container, or None if it is gone or not running."""
            attrs = client.containers.get(payload["container_id"]).attrs
            if not _dig(attrs, "State", "Running"):
                return None
            return str(_dig(attrs, "HostConfig", "RestartPolicy", "Name") or "no")

        try:
            policy = await asyncio.to_thread(_running_policy)
            if policy not in (None, "always", "unless-stopped"):
                await asyncio.sleep(START_SETTLE_SECONDS)
                policy = await asyncio.to_thread(_running_policy)
            if policy is not None:
                await self._announce(payload)
        except Exception as exc:  # removed meanwhile, or disconnected (reconnecting re-announces)
            logger.debug("container %s not reported: %s", payload["container_name"], exc)

    async def _announce_running_containers(self, client: Any) -> None:
        def _list() -> List[Dict[str, Any]]:
            found = []
            filters = {"label": "%s=true" % MANAGED_LABEL} if self.config.managed_only else {}
            for container in client.containers.list(filters=filters, ignore_removed=True):
                labels = dict(getattr(container, "labels", None) or {})
                if not _in_scope(labels, self.config.managed_only) or _is_oneoff(labels):
                    continue
                image = ""
                try:
                    image = (container.attrs.get("Config") or {}).get("Image", "") or ""
                except Exception:
                    pass
                found.append(
                    {
                        "event": "start",
                        "container_id": container.id,
                        "container_name": container.name,
                        "labels": _reported_labels(labels),
                        "image": image,
                    }
                )
            return found

        self._announced.clear()
        containers = await asyncio.to_thread(_list)
        for payload in containers:
            await self._announce(payload)
        logger.info("reporting %d running container(s)", len(containers))

    @staticmethod
    def _drain_in_thread(iterable: Any) -> "asyncio.Queue[Tuple[str, Any]]":
        """Drain a blocking iterator on a daemon thread into an asyncio queue of
        ("item", value) / ("error", exc) / ("end", None) tuples."""
        loop = asyncio.get_running_loop()
        queue: "asyncio.Queue[Tuple[str, Any]]" = asyncio.Queue()

        def _put(item: Tuple[str, Any]) -> None:
            try:
                loop.call_soon_threadsafe(queue.put_nowait, item)
            except RuntimeError:  # loop already closed
                pass

        def _drain() -> None:
            try:
                for item in iterable:
                    _put(("item", item))
            except Exception as exc:
                _put(("error", exc))
            else:
                _put(("end", None))

        threading.Thread(target=_drain, daemon=True).start()
        return queue

    async def _iterate_in_thread(self, iterable: Any):
        """Async-iterate a blocking iterator."""
        queue = self._drain_in_thread(iterable)
        while True:
            kind, value = await queue.get()
            if kind == "item":
                yield value
            elif kind == "error":
                raise value
            else:
                return

    # -- (c) receive loop --------------------------------------------------

    async def receive_loop(self, ws: Any) -> None:
        async for raw in ws:
            try:
                message = json.loads(raw)
            except (TypeError, ValueError):
                logger.warning("ignoring non-JSON message from control plane")
                continue
            if not isinstance(message, dict):
                continue
            message_type = message.get("type")
            payload = message.get("payload")
            if not isinstance(payload, dict):
                payload = {}
            request_id = message.get("request_id")
            if request_id is not None and not isinstance(request_id, str):
                request_id = str(request_id)

            if message_type == "registered":
                self._on_registered(payload)
                continue
            if message_type not in self._handlers:
                if request_id is not None:
                    await self._reply(ws, request_id, False, "", "unknown command type")
                else:
                    logger.debug("ignoring message of type %r", message_type)
                continue

            if message_type in ("open_terminal", "terminal_input", "close_terminal"):
                # Quick, and keystroke order matters: handle in line.
                await self.handle_command(ws, message_type, payload, request_id)
            else:
                # Potentially slow (compose pull): don't block the receive loop.
                task = asyncio.ensure_future(self.handle_command(ws, message_type, payload, request_id))
                self._command_tasks.add(task)
                task.add_done_callback(self._command_tasks.discard)

    def _on_registered(self, payload: Dict[str, Any]) -> None:
        self._registered = True
        logger.info("registered with the control plane")  # install.sh waits for this line
        new_token = payload.get("auth_token")
        if isinstance(new_token, str) and new_token and new_token != self.auth_token:
            self.auth_token = new_token
            try:
                self.token_store.save(new_token, self.config.enrollment_token)
                logger.info("enrolled; auth token stored")
            except OSError as exc:
                logger.error("could not persist auth token: %s", exc)

    async def handle_command(self, ws: Any, command_type: str, payload: Dict[str, Any], request_id: Optional[str]) -> None:
        ok, output, error = True, "", ""
        try:
            result = await self._handlers[command_type](payload)
            output = "" if result is None else result
        except CommandError as exc:
            ok, error = False, str(exc)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("command %s failed", command_type)
            ok, error = False, _describe_exception(exc)
        if command_type != "terminal_input":
            logger.info("command %s -> %s%s", command_type, "ok" if ok else "error", "" if ok else ": " + error)
        if request_id is not None:
            await self._reply(ws, request_id, ok, output, error)

    async def _reply(self, ws: Any, request_id: str, ok: bool, output: Any, error: str) -> None:
        try:
            await self.send("command_result", {"ok": ok, "output": output, "error": error}, request_id=request_id, ws=ws)
        except Exception as exc:
            logger.debug("could not deliver command_result %s: %s", request_id, exc)

    # -- docker helpers ----------------------------------------------------

    def _get_container(self, name: str) -> Any:
        """Look up a container (blocking). Refuses one SiteOps may not act on."""
        import docker.errors

        try:
            container = self.docker.containers.get(name)
        except docker.errors.NotFound:
            raise CommandError("container not found: %s" % name)
        self._check_scope([container], "container")
        return container

    def _check_scope(self, containers: List[Any], what: str) -> None:
        labels = [getattr(c, "labels", None) for c in containers]
        if self.config.managed_only:
            if not any(_in_scope(item, True) for item in labels):
                raise CommandError("%s is not managed by SiteOps (missing label %s=true)" % (what, MANAGED_LABEL))
        elif not all(_in_scope(item, False) for item in labels):
            raise CommandError("%s is excluded from SiteOps (label %s=false)" % (what, MANAGED_LABEL))

    def _compose_base_argv(self, project: str) -> Tuple[List[str], str]:
        """Fixed `docker compose` argv prefix + working dir for a known project (blocking).

        Uses the same directory, compose files and env files the project was started
        with; anything missing is an error, because continuing without it could recreate
        the containers with a different configuration.
        """
        containers = self.docker.containers.list(
            all=True, filters={"label": "com.docker.compose.project=%s" % project}
        )
        if not containers:
            raise CommandError("unknown compose project: %s" % project)
        self._check_scope(containers, "compose project")
        all_labels = [getattr(c, "labels", None) or {} for c in containers]
        if len({labels.get("com.docker.compose.project.working_dir", "") for labels in all_labels}) > 1:
            raise CommandError("more than one directory on this host uses the compose project name %s" % project)
        # Containers created at different times can list different files: the newest is current.
        newest = max(containers, key=lambda c: str(_dig(getattr(c, "attrs", None), "Created") or ""))
        labels = getattr(newest, "labels", None) or {}
        working_dir = labels.get("com.docker.compose.project.working_dir", "")
        if not working_dir or not os.path.isabs(working_dir) or not os.path.isdir(working_dir):
            raise CommandError("compose project directory not found on this host")
        argv = ["docker", "compose", "-p", project, "--project-directory", working_dir]
        for label, flag in (("environment_file", "--env-file"), ("config_files", "-f")):
            for name in (labels.get("com.docker.compose.project." + label) or "").split(","):
                if not name.strip():
                    continue
                path = os.path.join(working_dir, name.strip())
                if not os.path.isfile(path):
                    raise CommandError("%s, which this project was started with, no longer exists" % path)
                argv += [flag, path]
        return argv, working_dir

    async def _compose_pull_up(self, project: str, rollback_tag: str = "") -> str:
        lock = self._compose_locks.setdefault(project, asyncio.Lock())
        if lock.locked():
            raise CommandError("another deploy is already running for this project")
        async with lock:
            base, working_dir = await asyncio.to_thread(self._compose_base_argv, project)
            env = dict(os.environ)
            # Don't hand the agent's own credentials to compose / its plugins.
            for key in ("SITEOPS_ENROLLMENT_TOKEN", "SITEOPS_AUTH_TOKEN"):
                env.pop(key, None)
            if rollback_tag:
                env.update({"SITEOPS_TAG": rollback_tag, "IMAGE_TAG": rollback_tag, "TAG": rollback_tag})

            async def compose(*step: str) -> str:
                code, text = await self.run_process(base + list(step), COMPOSE_TIMEOUT, env=env, cwd=working_dir)
                if code != 0:
                    raise CommandError(
                        "docker compose %s failed (exit %s): %s" % (step[0], code, _tail_text(text, 4000).strip())
                    )
                return text

            # Look before touching anything. The resolved configuration holds the
            # project's secrets: it is only inspected here, never logged or sent.
            config = await compose("config", "--format", "json")
            unset = sorted(set(UNSET_VARIABLE_RE.findall(config)))
            if unset:
                raise CommandError(
                    "not deployed: %s not set on this server, so containers could start with blank values. "
                    "Add to %s (an empty value is fine)." % (", ".join(unset), os.path.join(working_dir, ".env"))
                )
            services = _parse_compose_config(config)
            if rollback_tag and not any(
                str(service.get("image") or "").endswith(":" + rollback_tag) for service in services.values()
            ):
                raise CommandError(
                    "not rolled back: no image in this project uses the tag. Reference it in the compose "
                    "file, e.g. image: app:${IMAGE_TAG:-latest}"
                )

            outputs = []
            pull = [name for name, service in services.items() if _must_pull(service)]
            if pull:
                outputs.append(await compose("pull", "--", *pull))
            built_here = [name for name in services if name not in pull]
            if built_here:
                outputs.append(
                    "Built on this server, not pulled: %s. Build a new image first to ship new code.\n"
                    % ", ".join(built_here)
                )
            # No --remove-orphans: on a server SiteOps didn't set up, an "orphan" can be
            # another stack that happens to share the project name.
            outputs.append(await compose("up", "-d"))
            return _tail_text("".join(outputs))

    # -- commands ----------------------------------------------------------

    async def cmd_restart_container(self, payload: Dict[str, Any]) -> str:
        name = _require_str(payload, "container", CONTAINER_RE)

        def _restart() -> str:
            container = self._get_container(name)
            container.restart(timeout=RESTART_TIMEOUT)
            return "restarted %s" % getattr(container, "name", name)

        return await asyncio.to_thread(_restart)

    async def cmd_compose_pull_up(self, payload: Dict[str, Any]) -> str:
        project = _require_str(payload, "compose_project", COMPOSE_PROJECT_RE)
        return await self._compose_pull_up(project)

    async def cmd_rollback(self, payload: Dict[str, Any]) -> str:
        project = _require_str(payload, "compose_project", COMPOSE_PROJECT_RE)
        tag = _require_str(payload, "target_tag", IMAGE_TAG_RE)
        return await self._compose_pull_up(project, rollback_tag=tag)

    def _find_nginx_container(self) -> Any:
        """The container nginx_reload applies to, or None for the host's nginx (blocking)."""
        import docker.errors

        name = self.config.nginx_container
        if name:
            if not CONTAINER_RE.match(name):
                raise CommandError("SITEOPS_NGINX_CONTAINER is not a valid container name")
            try:
                return self.docker.containers.get(name)
            except docker.errors.NotFound:
                raise CommandError("nginx container not found: %s" % name)
        # Whatever publishes 80/443 is the web server here, even if the host has an nginx too.
        try:
            candidates = [c for c in self.docker.containers.list(ignore_removed=True) if _publishes_web_port(c)]
        except Exception as exc:  # Docker is down or absent: the host's nginx may still be there
            logger.debug("could not look for an nginx container: %s", exc)
            return None
        for container in candidates:
            if not _in_scope(getattr(container, "labels", None), self.config.managed_only):
                continue
            try:
                code, _ = container.exec_run(["nginx", "-v"])
            except docker.errors.APIError:
                continue
            if code == 0:
                return container
        return None

    async def cmd_nginx_reload(self, payload: Dict[str, Any]) -> str:
        container = await asyncio.to_thread(self._find_nginx_container)
        if container is not None:

            def _reload_in_container() -> str:
                collected = []
                for argv in (["nginx", "-t"], ["nginx", "-s", "reload"]):
                    code, out = container.exec_run(argv)
                    text = (out or b"").decode("utf-8", "replace")
                    collected.append(text)
                    if code != 0:
                        raise CommandError("%s failed (exit %s): %s" % (" ".join(argv), code, text.strip()))
                return _tail_text("".join(collected))

            return await asyncio.to_thread(_reload_in_container)

        nginx = shutil.which("nginx", path="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin")
        if not nginx:
            raise CommandError("nginx is not installed on this host")
        collected = []
        for argv in ([nginx, "-t"], [nginx, "-s", "reload"]):  # validate config, then reload
            code, text = await self.run_process(argv, NGINX_TIMEOUT)
            collected.append(text)
            if code != 0:
                raise CommandError("nginx %s failed (exit %s): %s" % (argv[1], code, text.strip()))
        return _tail_text("".join(collected))

    async def cmd_get_logs(self, payload: Dict[str, Any]) -> List[str]:
        """Return the last N (optionally filtered) lines as a list, and start a
        live tail that pushes new lines as ``log_chunk`` messages."""
        name = _require_str(payload, "container", CONTAINER_RE)
        try:
            wanted = int(payload.get("lines", 200))
        except (TypeError, ValueError):
            raise CommandError("invalid 'lines'")
        wanted = max(1, min(wanted, MAX_LOG_LINES))
        search = payload.get("search")
        if search is not None and not isinstance(search, str):
            raise CommandError("invalid 'search'")
        needle = (search or "").lower()[:256]

        def _fetch() -> List[str]:
            container = self._get_container(name)
            tail = MAX_LOG_SCAN_LINES if needle else wanted
            raw = container.logs(stdout=True, stderr=True, tail=tail)
            lines = [line[:MAX_LOG_LINE_CHARS] for line in raw.decode("utf-8", "replace").splitlines()]
            if needle:  # plain case-insensitive substring match -- never a regex
                lines = [line for line in lines if needle in line.lower()]
            lines = lines[-wanted:]
            total = 0
            for index in range(len(lines) - 1, -1, -1):
                total += len(lines[index])
                if total > MAX_LOG_TOTAL_CHARS:
                    return lines[index + 1:]
            return lines

        lines = await asyncio.to_thread(_fetch)
        if payload.get("follow", True) and self.config.log_follow_seconds > 0:
            self._start_log_follower(name)
        return lines

    def _start_log_follower(self, name: str) -> None:
        expires_at = time.monotonic() + self.config.log_follow_seconds
        existing = self._log_followers.get(name)
        if existing is not None and existing.task is not None and not existing.task.done():
            existing.expires_at = expires_at  # keep-alive
            return
        if len(self._log_followers) >= MAX_LOG_FOLLOWERS:
            oldest = min(self._log_followers.values(), key=lambda f: f.expires_at)
            self._stop_log_follower(oldest.container)
        follower = LogFollower(name)
        follower.expires_at = expires_at
        follower.task = asyncio.ensure_future(self._follow_logs(follower))
        self._log_followers[name] = follower

    async def _follow_logs(self, follower: LogFollower) -> None:
        name = follower.container
        try:
            def _open() -> Any:
                return self._get_container(name).logs(stream=True, follow=True, stdout=True, stderr=True, tail=0)

            follower.stream = await asyncio.to_thread(_open)
            loop = asyncio.get_running_loop()
            loop.call_later(1.0, self._check_follower_expiry, follower)
            queue = self._drain_in_thread(follower.stream)
            pending = ""
            finished = False
            while not finished:
                # Block for the first chunk, then sweep up whatever else is
                # already waiting so a burst becomes one message.
                items = [await queue.get()]
                while not queue.empty() and len(items) < 500:
                    items.append(queue.get_nowait())
                batch: List[str] = []
                for kind, chunk in items:
                    if kind != "item":
                        finished = True
                        break
                    pending += chunk.decode("utf-8", "replace") if isinstance(chunk, bytes) else str(chunk)
                    *complete, pending = pending.split("\n")
                    batch.extend(line.rstrip("\r")[:MAX_LOG_LINE_CHARS] for line in complete)
                    if len(pending) > MAX_LOG_LINE_CHARS:
                        batch.append(pending[:MAX_LOG_LINE_CHARS])
                        pending = ""
                if finished and pending:
                    batch.append(pending)
                if batch:
                    await self.send("log_chunk", {"container": name, "lines": batch})
                    await asyncio.sleep(0.1)  # let the next burst accumulate
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("log follower for %s stopped: %s", name, exc)
        finally:
            _close_quietly(follower.stream)
            if self._log_followers.get(name) is follower:
                self._log_followers.pop(name, None)

    def _check_follower_expiry(self, follower: LogFollower) -> None:
        if self._log_followers.get(follower.container) is not follower:
            return
        if time.monotonic() >= follower.expires_at:
            self._stop_log_follower(follower.container)
            return
        asyncio.get_running_loop().call_later(1.0, self._check_follower_expiry, follower)

    def _stop_log_follower(self, name: str) -> None:
        follower = self._log_followers.pop(name, None)
        if follower is None:
            return
        _close_quietly(follower.stream)
        if follower.task is not None:
            follower.task.cancel()

    def _stop_all_log_followers(self) -> None:
        for name in list(self._log_followers):
            self._stop_log_follower(name)

    # -- terminal commands -------------------------------------------------

    def _require_terminal(self) -> None:
        if not self.config.terminal_enabled:
            raise CommandError("the emergency terminal is disabled on this server")

    async def cmd_open_terminal(self, payload: Dict[str, Any]) -> str:
        self._require_terminal()
        session_id = _require_str(payload, "session_id", SESSION_ID_RE)
        cols = _clamp_dimension(payload.get("cols"), 80)
        rows = _clamp_dimension(payload.get("rows"), 24)
        self.terminals.open(session_id, cols=cols, rows=rows)
        return "terminal opened"

    async def cmd_terminal_input(self, payload: Dict[str, Any]) -> str:
        self._require_terminal()
        session_id = _require_str(payload, "session_id", SESSION_ID_RE)
        session = self.terminals.get(session_id)
        if "cols" in payload and "rows" in payload:
            self.terminals.resize(session, _clamp_dimension(payload["cols"], 80), _clamp_dimension(payload["rows"], 24))
        data = payload.get("data", "")
        if not isinstance(data, str):
            raise CommandError("invalid 'data'")
        encoded = data.encode("utf-8", "replace")
        if len(encoded) > MAX_TERMINAL_INPUT_BYTES:
            raise CommandError("terminal input too large")
        # The one and only sink for terminal input: the PTY master fd.
        self.terminals.write(session, encoded)
        return ""

    async def cmd_close_terminal(self, payload: Dict[str, Any]) -> str:
        session_id = _require_str(payload, "session_id", SESSION_ID_RE)
        self.terminals.close(session_id)
        return "terminal closed"


def _close_quietly(stream: Any) -> None:
    close = getattr(stream, "close", None)
    if close is None:
        return
    try:
        close()
    except Exception:
        pass


def _is_connection_error(exc: BaseException) -> bool:
    if isinstance(exc, ConnectionError):
        return True
    return type(exc).__name__.startswith("ConnectionClosed")


def _describe_exception(exc: BaseException) -> str:
    text = str(exc).strip() or type(exc).__name__
    return _tail_text("%s: %s" % (type(exc).__name__, text), 2000)


# --------------------------------------------------------------------------
# entrypoint
# --------------------------------------------------------------------------


async def _amain(config: Config) -> None:
    agent = Agent(config)
    loop = asyncio.get_running_loop()
    runner = asyncio.ensure_future(agent.run_forever())
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, runner.cancel)
    try:
        await runner
    except asyncio.CancelledError:
        logger.info("shutting down")
    finally:
        agent.terminals.close_all()


def main(argv: Optional[List[str]] = None) -> int:
    logging.basicConfig(
        level=os.environ.get("SITEOPS_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    config = Config.from_env(argv)
    try:
        config.validate()
        asyncio.run(_amain(config))
    except ValueError as exc:
        logger.error("%s", exc)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
