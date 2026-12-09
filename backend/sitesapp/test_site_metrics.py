"""Per-site (container) metrics: record_container_metrics, /api/sites/metrics/, dashboard fields."""

from datetime import datetime, timedelta, timezone as dt_timezone
from unittest import mock

import pytest
from django.urls import resolve
from model_bakery import baker
from rest_framework.test import APIClient

from servers.models import Server
from sitesapp.models import Site, SiteMetricSample
from sitesapp.services import record_container_metrics
from sitesapp.views import SiteDetailView, SiteMetricsView

pytestmark = pytest.mark.django_db

URL = "/api/sites/metrics/"
NOW = datetime(2026, 11, 14, 12, 0, 7, tzinfo=dt_timezone.utc)

CONTAINER = {
    "name": "acme_web_1",
    "id": "abc123",
    "status": "running",
    "health": "unhealthy",
    "restart_count": 5,
    "cpu_pct": 12.5,
    "mem_bytes": 2.5e8,
    "mem_limit_bytes": 1e9,
    "mem_pct": 25.0,
    "net_rx_bps": 10.0,
    "net_tx_bps": 20.0,
}


def at(**delta):
    return NOW + timedelta(**delta)


@pytest.fixture
def server():
    return baker.make(Server, name="web-1")


@pytest.fixture
def frozen_now():
    with mock.patch("django.utils.timezone.now", return_value=NOW):
        yield NOW


@pytest.fixture
def viewer_client():
    client = APIClient()
    client.force_authenticate(baker.make("accounts.User", role="viewer"))
    return client


# ---------------------------------------------------------------- model / serializer


def test_site_new_field_defaults(server):
    site = Site.objects.create(server=server, container_name="c")
    site.refresh_from_db()
    assert (site.last_metrics, site.health, site.restart_count) == ({}, "", 0)


def test_site_samples_cascade(server):
    site = baker.make(Site, server=server, container_name="c")
    baker.make(SiteMetricSample, site=site, ts=NOW)
    assert site.metric_samples.count() == 1
    site.delete()
    assert SiteMetricSample.objects.count() == 0
    assert any(index.fields == ["site", "ts"] for index in SiteMetricSample._meta.indexes)


def test_dashboard_and_detail_expose_new_fields(server, viewer_client):
    site = baker.make(
        Site, server=server, container_name="acme_web_1", last_metrics={"cpu_pct": 3.0}, health="healthy", restart_count=2
    )
    data = viewer_client.get("/api/sites/dashboard/").json()
    row = data["servers"][0]["sites"][0]
    assert row["last_metrics"] == {"cpu_pct": 3.0}
    assert row["health"] == "healthy"
    assert row["restart_count"] == 2

    detail = viewer_client.get(f"/api/sites/{site.id}/").json()
    assert (detail["last_metrics"], detail["health"], detail["restart_count"]) == ({"cpu_pct": 3.0}, "healthy", 2)


# ---------------------------------------------------------------- record_container_metrics


def test_record_updates_matching_site_and_adds_sample(server):
    site = baker.make(Site, server=server, container_name="acme_web_1")
    written = record_container_metrics(server, [CONTAINER, {"name": "stranger_1", "cpu_pct": 1.0}], NOW)

    assert written == 1
    site.refresh_from_db()
    assert site.last_metrics == CONTAINER
    assert site.health == "unhealthy"
    assert site.restart_count == 5
    assert site.last_seen_at == NOW
    sample = SiteMetricSample.objects.get()
    assert sample.site_id == site.pk and sample.ts == NOW
    assert (sample.cpu_pct, sample.mem_pct, sample.mem_bytes, sample.net_rx_bps, sample.net_tx_bps) == (
        12.5,
        25.0,
        2.5e8,
        10.0,
        20.0,
    )
    # Unknown containers never create Sites.
    assert Site.objects.count() == 1


def test_record_only_touches_sites_on_that_server(server):
    other = baker.make(Server, name="web-2")
    other_site = baker.make(Site, server=other, container_name="acme_web_1")
    assert record_container_metrics(server, [CONTAINER], NOW) == 0
    other_site.refresh_from_db()
    assert other_site.last_metrics == {} and other_site.restart_count == 0


def test_record_clears_health_when_container_has_no_healthcheck(server):
    site = baker.make(Site, server=server, container_name="acme_web_1", health="healthy")
    record_container_metrics(server, [{**CONTAINER, "health": None}], NOW)
    site.refresh_from_db()
    assert site.health == ""


@pytest.mark.parametrize("containers", [None, "x", 5, {"name": "acme_web_1"}, [], [None, 1, "acme_web_1", {}]])
def test_record_ignores_malformed_lists(server, containers):
    baker.make(Site, server=server, container_name="acme_web_1")
    assert record_container_metrics(server, containers, NOW) == 0
    assert SiteMetricSample.objects.count() == 0


def test_record_coerces_untrusted_values(server):
    site = baker.make(Site, server=server, container_name="acme_web_1", restart_count=9)
    hostile = {
        "name": "acme_web_1",
        "id": ["x"],
        "status": "r" * 100,
        "health": "h" * 100,
        "restart_count": -1,
        "cpu_pct": "100",
        "mem_bytes": True,
        "mem_pct": float("nan"),
        "net_rx_bps": {"a": 1},
        "net_tx_bps": None,
        "extra": "dropped",
    }
    assert record_container_metrics(server, [hostile], NOW) == 1
    site.refresh_from_db()
    assert site.restart_count == 9
    assert site.health == "h" * 32
    assert site.last_metrics["status"] == "r" * 32
    assert site.last_metrics["id"] is None
    assert "extra" not in site.last_metrics
    sample = SiteMetricSample.objects.get()
    assert [sample.cpu_pct, sample.mem_bytes, sample.mem_pct, sample.net_rx_bps, sample.net_tx_bps] == [None] * 5


def test_record_default_ts_and_query_count(server, django_assert_max_num_queries):
    baker.make(Site, server=server, container_name="acme_web_1")
    baker.make(Site, server=server, container_name="acme_db_1")
    containers = [CONTAINER, {**CONTAINER, "name": "acme_db_1"}]
    with django_assert_max_num_queries(3):  # select sites, bulk update, bulk insert
        assert record_container_metrics(server, containers) == 2
    assert SiteMetricSample.objects.exclude(ts=None).count() == 2


# ---------------------------------------------------------------- /api/sites/metrics/


def test_metrics_url_is_not_swallowed_by_detail():
    assert resolve(URL).func.view_class is SiteMetricsView
    assert resolve("/api/sites/7/").func.view_class is SiteDetailView


def test_requires_authentication():
    assert APIClient().get(URL, {"metric": "cpu_pct"}).status_code == 403


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"metric": "load1"},  # server-only metric
        {"metric": "disk_pct"},
        {"metric": "id"},
        {"metric": "site_id"},
        {"metric": "cpu_pct", "range": "30d"},
        {"metric": "cpu_pct", "site": "abc"},
        {"metric": "cpu_pct", "site": "-1"},
        {"metric": "cpu_pct", "site": "1.5"},
    ],
)
def test_invalid_params_are_400(viewer_client, params):
    assert viewer_client.get(URL, params).status_code == 400


def test_site_series_buckets_and_names(viewer_client, frozen_now, server):
    named = baker.make(Site, server=server, container_name="acme_web_1", display_name="Acme")
    unnamed = baker.make(Site, server=server, container_name="beta_web_1", display_name="")
    baker.make(SiteMetricSample, site=named, ts=at(seconds=-36), mem_bytes=100.0)
    baker.make(SiteMetricSample, site=named, ts=at(seconds=-17), mem_bytes=300.0)
    baker.make(SiteMetricSample, site=unnamed, ts=at(minutes=-30), mem_bytes=None)

    data = viewer_client.get(URL, {"metric": "mem_bytes", "range": "1h"}).json()
    assert data["metric"] == "mem_bytes" and data["range"] == "1h" and data["step_seconds"] == 30
    assert data["from"] == "2026-11-14T11:00:30Z" and data["to"] == "2026-11-14T12:00:07Z"
    by_id = {s["id"]: s for s in data["series"]}
    assert set(by_id) == {str(named.id), str(unnamed.id)}
    assert by_id[str(named.id)]["name"] == "Acme"
    assert by_id[str(unnamed.id)]["name"] == "beta_web_1"
    points = by_id[str(named.id)]["points"]
    assert len(points) == 120
    assert points[-2] == [int(datetime(2026, 11, 14, 11, 59, 30, tzinfo=dt_timezone.utc).timestamp()) * 1000, 200.0]
    assert points[-1][1] is None
    assert all(value is None for _, value in by_id[str(unnamed.id)]["points"])


@pytest.mark.parametrize("metric", ["cpu_pct", "mem_pct", "mem_bytes", "net_rx_bps", "net_tx_bps"])
def test_every_site_metric_is_queryable(viewer_client, frozen_now, server, metric):
    site = baker.make(Site, server=server, container_name="c")
    baker.make(SiteMetricSample, site=site, ts=at(seconds=-1), **{metric: 9.0})
    data = viewer_client.get(URL, {"metric": metric, "range": "15m"}).json()
    assert data["step_seconds"] == 15
    assert data["series"][0]["points"][-1][1] == 9.0


def test_site_filtering(viewer_client, frozen_now, server):
    active_a = baker.make(Site, server=server, container_name="a", display_name="a")
    active_b = baker.make(Site, server=server, container_name="b", display_name="b")
    inactive = baker.make(Site, server=server, container_name="c", display_name="c", status=Site.Status.INACTIVE)

    data = viewer_client.get(URL, {"metric": "cpu_pct"}).json()
    assert [s["id"] for s in data["series"]] == [str(active_a.id), str(active_b.id)]

    data = viewer_client.get(f"{URL}?metric=cpu_pct&site={inactive.id}&site={active_b.id}").json()
    assert sorted(s["id"] for s in data["series"]) == sorted([str(inactive.id), str(active_b.id)])

    data = viewer_client.get(URL, {"metric": "cpu_pct", "site": "999999"}).json()
    assert data["series"] == []
