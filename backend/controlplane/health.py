"""Liveness/readiness probe for the load balancer and container healthchecks.

GET /healthz -> 200 {"status": "ok"} when the database and Redis both answer,
503 {"status": "degraded", ...} otherwise. Unauthenticated; reveals nothing else.
"""

from __future__ import annotations

import logging

from django.core.cache import cache
from django.db import connection
from django.http import JsonResponse

logger = logging.getLogger(__name__)


def _database_ok() -> bool:
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
        return True
    except Exception:
        logger.exception("healthz: database check failed")
        return False


def _cache_ok() -> bool:
    try:
        cache.set("healthz", "1", 10)
        return cache.get("healthz") == "1"
    except Exception:
        logger.exception("healthz: cache check failed")
        return False


def healthz(request):
    checks = {"database": _database_ok(), "redis": _cache_ok()}
    healthy = all(checks.values())
    return JsonResponse(
        {"status": "ok" if healthy else "degraded", "checks": checks}, status=200 if healthy else 503
    )
