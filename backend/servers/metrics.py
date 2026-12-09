"""Metric history helpers shared by the servers and sitesapp metrics endpoints.

- ``coerce_number``: the agent is semi-trusted input; anything that isn't a finite
  number becomes None before it is stored.
- ``metrics_response``: validates ``metric``/``range`` query params against a
  whitelist and downsamples samples into fixed, step-aligned buckets.

Bucketing is done in Python over ``values_list(owner, ts, field)`` (one ordered
query, three columns) so it behaves the same on Postgres and SQLite. At 15s
heartbeats, 7 days is ~40k rows per server, which is fine at this scale.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone as dt_timezone
from typing import Any, Iterable, Sequence

from django.utils import timezone
from rest_framework.exceptions import ValidationError

RANGES = {
    "15m": 15 * 60,
    "1h": 60 * 60,
    "6h": 6 * 60 * 60,
    "24h": 24 * 60 * 60,
    "7d": 7 * 24 * 60 * 60,
}
DEFAULT_RANGE = "1h"
MAX_POINTS = 120
MIN_STEP = 15
# Steps are rounded up to one of these so bucket edges land on round times.
NICE_STEPS = (15, 30, 60, 120, 180, 300, 600, 900, 1200, 1800, 3600, 7200, 10800, 21600, 43200, 86400)

SERVER_METRICS = (
    "cpu_pct",
    "mem_pct",
    "disk_pct",
    "load1",
    "net_rx_bps",
    "net_tx_bps",
    "disk_read_bps",
    "disk_write_bps",
)
SITE_METRICS = ("cpu_pct", "mem_pct", "mem_bytes", "net_rx_bps", "net_tx_bps")

_MAX_SAFE_INT = 2**53


def coerce_number(value: Any) -> int | float | None:
    """A finite int/float, or None for anything else (bools, strings, NaN, inf, huge)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        as_float = float(value)
    except OverflowError:
        return None
    if not math.isfinite(as_float):
        return None
    if isinstance(value, int) and abs(value) <= _MAX_SAFE_INT:
        return value
    return as_float


def step_for(range_seconds: int) -> int:
    raw = max(MIN_STEP, math.ceil(range_seconds / MAX_POINTS))
    return next((step for step in NICE_STEPS if step >= raw), raw)


def _iso(value: datetime) -> str:
    text = value.isoformat()
    return text[:-6] + "Z" if text.endswith("+00:00") else text


def parse_query(request, allowed_metrics: Sequence[str]) -> tuple[str, str]:
    """Validate ?metric= and ?range=; raises ValidationError (400) otherwise."""
    metric = request.query_params.get("metric", "")
    if metric not in allowed_metrics:
        raise ValidationError({"metric": f"Must be one of: {', '.join(allowed_metrics)}."})
    range_key = request.query_params.get("range") or DEFAULT_RANGE
    if range_key not in RANGES:
        raise ValidationError({"range": f"Must be one of: {', '.join(RANGES)}."})
    return metric, range_key


class Window:
    """The step-aligned buckets a response covers: start, start+step, ..., last."""

    def __init__(self, range_key: str, now: datetime | None = None):
        self.range_key = range_key
        self.now = now or timezone.now()
        self.step = step_for(RANGES[range_key])
        now_epoch = self.now.timestamp()
        self.first = math.ceil((now_epoch - RANGES[range_key]) / self.step) * self.step
        self.last = math.floor(now_epoch / self.step) * self.step
        self.count = (self.last - self.first) // self.step + 1

    @property
    def start(self) -> datetime:
        return datetime.fromtimestamp(self.first, tz=dt_timezone.utc)

    @property
    def end(self) -> datetime:
        """Exclusive upper bound of the last bucket."""
        return datetime.fromtimestamp(self.last + self.step, tz=dt_timezone.utc)

    def sample_filter(self) -> dict[str, datetime]:
        return {"ts__gte": self.start, "ts__lt": self.end}


def build_series(
    window: Window,
    owners: Iterable[tuple[Any, str]],
    rows: Iterable[tuple[Any, datetime, float | None]],
) -> list[dict[str, Any]]:
    """Average samples into buckets. Buckets without samples are null (chart gaps).

    ``owners``: (id, name) per series, in output order.
    ``rows``: (owner_id, ts, value), any order.
    """
    owners = list(owners)
    sums = {owner_id: [0.0] * window.count for owner_id, _ in owners}
    counts = {owner_id: [0] * window.count for owner_id, _ in owners}
    first, step, count = window.first, window.step, window.count
    for owner_id, ts, value in rows:
        if value is None or owner_id not in sums:
            continue
        index = int((ts.timestamp() - first) // step)
        if 0 <= index < count:
            sums[owner_id][index] += value
            counts[owner_id][index] += 1

    series = []
    for owner_id, name in owners:
        owner_sums, owner_counts = sums[owner_id], counts[owner_id]
        points = [
            [(first + i * step) * 1000, round(owner_sums[i] / owner_counts[i], 4) if owner_counts[i] else None]
            for i in range(count)
        ]
        series.append({"id": str(owner_id), "name": name, "points": points})
    return series


def metrics_response(
    metric: str,
    window: Window,
    owners: Iterable[tuple[Any, str]],
    rows: Iterable[tuple[Any, datetime, float | None]],
) -> dict[str, Any]:
    return {
        "metric": metric,
        "range": window.range_key,
        "step_seconds": window.step,
        "from": _iso(window.start),
        "to": _iso(window.now),
        "series": build_series(window, owners, rows),
    }


def sanitize_host_metrics(payload: dict[str, Any]) -> dict[str, Any]:
    """Heartbeat payload as stored in Server.last_metrics: minus ``containers``,
    known numeric keys coerced, anything else kept only if it's a small scalar."""
    clean: dict[str, Any] = {}
    for key, value in list(payload.items())[:100]:
        if key == "containers" or not isinstance(key, str) or len(key) > 64:
            continue
        if key in HOST_NUMERIC_KEYS:
            clean[key] = coerce_number(value)
        elif value is None or isinstance(value, bool):
            clean[key] = value
        elif isinstance(value, (int, float)):
            clean[key] = coerce_number(value)
        elif isinstance(value, str):
            clean[key] = value[:256]
        # nested lists/objects from the agent are dropped
    return clean


HOST_NUMERIC_KEYS = frozenset(
    {
        "cpu_pct",
        "mem_pct",
        "disk_pct",
        "load1",
        "load5",
        "load15",
        "mem_total_bytes",
        "mem_used_bytes",
        "disk_total_bytes",
        "disk_used_bytes",
        "net_rx_bps",
        "net_tx_bps",
        "disk_read_bps",
        "disk_write_bps",
        "uptime_s",
        "cpu_count",
    }
)
