"""Periodic housekeeping for the servers app (scheduled in CELERY_BEAT_SCHEDULE)."""

from __future__ import annotations

from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.utils import timezone

from sitesapp.models import SiteMetricSample

from .models import ServerMetricSample


@shared_task
def prune_metric_samples() -> dict[str, int]:
    """Delete server and site metric samples older than METRICS_RETENTION_DAYS (default 7)."""
    days = getattr(settings, "METRICS_RETENTION_DAYS", 7)
    cutoff = timezone.now() - timedelta(days=days)
    server_deleted, _ = ServerMetricSample.objects.filter(ts__lt=cutoff).delete()
    site_deleted, _ = SiteMetricSample.objects.filter(ts__lt=cutoff).delete()
    return {"server_samples": server_deleted, "site_samples": site_deleted}
