"""Metric history: heartbeat persistence, /api/servers/metrics/, retention task."""

from datetime import datetime, timedelta, timezone as dt_timezone
from unittest import mock

import pytest
from asgiref.sync import async_to_sync
from channels.db import database_sync_to_async
from channels.routing import URLRouter
from channels.testing import WebsocketCommunicator
from django.conf import settings as django_settings
from django.urls import resolve
from django.utils import timezone
from model_bakery import baker
from rest_framework.test import APIClient

from servers import agent_registry
from servers.metrics import RANGES, Window, coerce_number, sanitize_host_metrics, step_for
from servers.models import Server, ServerMetricSample
from servers.routing import websocket_urlpatterns
from servers.tasks import prune_metric_samples
from servers.tokens import generate_token, hash_token
from servers.views import ServerMetricsView
from sitesapp.models import Site, SiteMetricSample

URL = "/api/servers/metrics/"
NOW = datetime(2026, 11, 14, 12, 0, 7, tzinfo=dt_timezone.utc)


def at(**delta):
    """A timestamp relative to NOW, e.g. at(minutes=-5)."""
    return NOW + timedelta(**delta)


def epoch_ms(value):
    return int(value.timestamp()) * 1000


@pytest.fixture
def frozen_now():
    with mock.patch("django.utils.timezone.now", return_value=NOW):
        yield NOW


@pytest.fixture
def viewer_client():
    client = APIClient()
    client.force_authenticate(baker.make("accounts.User", role="viewer"))
    return client


# ---------------------------------------------------------------- helpers / math


def test_coerce_number():
    assert coerce_number(12.5) == 12.5
    assert coerce_number(40) == 40
    for bad in ("12", None, True, False, [], {}, float("nan"), float("inf"), 10**400):
        assert coerce_number(bad) is None


def test_step_for_each_range():
    assert {key: step_for(seconds) for key, seconds in RANGES.items()} == {
        "15m": 15,
        "1h": 30,
        "6h": 180,
        "24h": 900,
        "7d": 7200,
    }
    for seconds in RANGES.values():
        window = Window(next(k for k, v in RANGES.items() if v == seconds), now=NOW)
        assert window.count <= 121
        assert window.first % window.step == 0 and window.last % window.step == 0


def test_sanitize_host_metrics_drops_containers_and_coerces():
    clean = sanitize_host_metrics(
        {
            "cpu_pct": "very high",
            "mem_pct": 40,
            "load1": 0.5,
            "net_rx_bps": None,
            "containers": [{"name": "x"}],
            "agent_note": "x" * 1000,
            "nested": {"a": 1},
        }
    )
    assert clean == {"cpu_pct": None, "mem_pct": 40, "load1": 0.5, "net_rx_bps": None, "agent_note": "x" * 256}


# ---------------------------------------------------------------- models


@pytest.mark.django_db
def test_samples_cascade_with_server():
    server = baker.make(Server, name="a")
    baker.make(ServerMetricSample, server=server, ts=NOW, cpu_pct=1.0)
    assert server.metric_samples.count() == 1
    server.delete()
    assert ServerMetricSample.objects.count() == 0


@pytest.mark.django_db
def test_sample_fields_are_nullable():
    sample = ServerMetricSample.objects.create(server=baker.make(Server, name="a"), ts=NOW)
    sample.refresh_from_db()
    assert sample.cpu_pct is None and sample.disk_write_bps is None
    assert any(index.fields == ["server", "ts"] for index in ServerMetricSample._meta.indexes)


# ---------------------------------------------------------------- AgentConsumer heartbeat

application = URLRouter(websocket_urlpatterns)

FULL_HEARTBEAT = {
    "cpu_pct": 12.5,
    "mem_pct": 40.0,
    "disk_pct": 71.0,
    "load1": 0.5,
    "load5": 0.4,
    "load15": 0.3,
    "mem_total_bytes": 8e9,
    "mem_used_bytes": 3.2e9,
    "disk_total_bytes": 1e11,
    "disk_used_bytes": 7.1e10,
    "net_rx_bps": 1000.0,
    "net_tx_bps": 500.0,
    "disk_read_bps": None,
    "disk_write_bps": 2048.0,
    "uptime_s": 3600.0,
    "cpu_count": 4,
    "containers": [
        {
            "name": "acme_web_1",
            "id": "abc",
            "status": "running",
            "health": "healthy",
            "restart_count": 3,
            "cpu_pct": 5.5,
            "mem_bytes": 1.5e8,
            "mem_limit_bytes": 1e9,
            "mem_pct": 15.0,
            "net_rx_bps": 100.0,
            "net_tx_bps": 50.0,
        },
        {"name": "not_a_site_1", "id": "def", "status": "running", "cpu_pct": 1.0},
    ],
}


@pytest.fixture
def clean_registry():
    agent_registry._connections.clear()
    agent_registry._pending.clear()
    yield
    agent_registry._connections.clear()
    agent_registry._pending.clear()


def run(coro_fn):
    return async_to_sync(coro_fn)()


async def connected_agent(server, token):
    comm = WebsocketCommunicator(application, f"/ws/agent/{server.id}/")
    connected, _ = await comm.connect()
    assert connected
    await comm.send_json_to({"type": "register", "payload": {"auth_token": token, "hostname": "h"}})
    await comm.receive_json_from()
    return comm


async def send_heartbeat(comm, payload):
    await comm.send_json_to({"type": "heartbeat", "payload": payload})
    assert await comm.receive_nothing(timeout=0.2)


def make_enrolled():
    token = generate_token()
    server = baker.make(Server, name="srv", auth_token_hash=hash_token(token), status="offline")
    return server, token


@database_sync_to_async
def db(fn):
    return fn()


@pytest.mark.django_db(transaction=True)
def test_heartbeat_persists_history_and_container_metrics(clean_registry):
    server, token = make_enrolled()
    site = baker.make(Site, server=server, container_name="acme_web_1", display_name="Acme")
    other_server = baker.make(Server, name="other")
    other_site = baker.make(Site, server=other_server, container_name="acme_web_1")

    async def body():
        comm = await connected_agent(server, token)
        await send_heartbeat(comm, FULL_HEARTBEAT)

        fresh = await db(lambda: Server.objects.get(pk=server.pk))
        expected = {k: v for k, v in FULL_HEARTBEAT.items() if k != "containers"}
        assert fresh.last_metrics == expected
        assert fresh.status == Server.Status.ONLINE

        samples = await db(lambda: list(ServerMetricSample.objects.filter(server=server)))
        assert len(samples) == 1
        sample = samples[0]
        assert (sample.cpu_pct, sample.mem_pct, sample.disk_pct, sample.load1) == (12.5, 40.0, 71.0, 0.5)
        assert (sample.net_rx_bps, sample.net_tx_bps) == (1000.0, 500.0)
        assert sample.disk_read_bps is None and sample.disk_write_bps == 2048.0
        assert sample.ts == fresh.last_seen_at

        updated = await db(lambda: Site.objects.get(pk=site.pk))
        assert updated.health == "healthy"
        assert updated.restart_count == 3
        assert updated.last_metrics["cpu_pct"] == 5.5
        assert updated.last_metrics["mem_limit_bytes"] == 1e9
        assert updated.last_seen_at == sample.ts
        site_samples = await db(lambda: list(SiteMetricSample.objects.all()))
        assert [(s.site_id, s.cpu_pct, s.mem_pct, s.mem_bytes, s.net_rx_bps, s.net_tx_bps) for s in site_samples] == [
            (site.pk, 5.5, 15.0, 1.5e8, 100.0, 50.0)
        ]
        # Unknown containers are ignored, never auto-created here; other servers untouched.
        assert await db(lambda: Site.objects.count()) == 2
        assert (await db(lambda: Site.objects.get(pk=other_site.pk))).last_metrics == {}

        await send_heartbeat(comm, FULL_HEARTBEAT)
        assert await db(lambda: ServerMetricSample.objects.count()) == 2
        assert await db(lambda: SiteMetricSample.objects.count()) == 2
        await comm.disconnect()

    run(body)


@pytest.mark.django_db(transaction=True)
def test_old_style_heartbeat_still_works(clean_registry):
    server, token = make_enrolled()

    async def body():
        comm = await connected_agent(server, token)
        await send_heartbeat(comm, {"cpu_pct": 1, "mem_pct": 2, "disk_pct": 3})
        assert (await db(lambda: Server.objects.get(pk=server.pk))).last_metrics == {
            "cpu_pct": 1,
            "mem_pct": 2,
            "disk_pct": 3,
        }
        sample = await db(lambda: ServerMetricSample.objects.get())
        assert (sample.cpu_pct, sample.load1, sample.net_rx_bps) == (1.0, None, None)
        await comm.disconnect()

    run(body)


@pytest.mark.parametrize(
    "containers",
    [
        "garbage",
        {"name": "acme_web_1"},
        [1, None, "x", {"name": 5}, {"no_name": True}, {"name": "x" * 1000}],
        [{"name": "acme_web_1", "cpu_pct": "lots", "mem_bytes": [1], "restart_count": "x", "health": {"a": 1}}],
        [{"name": "acme_web_1", "cpu_pct": float("inf")}],
    ],
)
@pytest.mark.django_db(transaction=True)
def test_bad_container_payloads_never_break_heartbeat(clean_registry, containers):
    server, token = make_enrolled()
    site = baker.make(Site, server=server, container_name="acme_web_1", restart_count=4)

    async def body():
        comm = await connected_agent(server, token)
        await send_heartbeat(comm, {"cpu_pct": "high", "mem_pct": 10, "containers": containers})
        fresh = await db(lambda: Server.objects.get(pk=server.pk))
        assert fresh.last_metrics == {"cpu_pct": None, "mem_pct": 10}
        sample = await db(lambda: ServerMetricSample.objects.get())
        assert sample.cpu_pct is None and sample.mem_pct == 10.0
        assert agent_registry.is_online(str(server.id))

        updated = await db(lambda: Site.objects.get(pk=site.pk))
        assert updated.restart_count == 4  # non-int restart_count leaves it alone
        site_samples = await db(lambda: list(SiteMetricSample.objects.all()))
        for s in site_samples:
            assert s.cpu_pct is None and s.mem_bytes is None
        await comm.disconnect()

    run(body)


@pytest.mark.django_db(transaction=True)
def test_container_recording_failure_keeps_heartbeat(clean_registry):
    server, token = make_enrolled()

    async def body():
        with mock.patch("servers.consumers.record_container_metrics", side_effect=RuntimeError("boom")):
            comm = await connected_agent(server, token)
            await send_heartbeat(comm, FULL_HEARTBEAT)
            assert (await db(lambda: Server.objects.get(pk=server.pk))).last_metrics["cpu_pct"] == 12.5
            assert await db(lambda: ServerMetricSample.objects.count()) == 1
            assert agent_registry.is_online(str(server.id))
            await send_heartbeat(comm, {"cpu_pct": 2})
            assert await db(lambda: ServerMetricSample.objects.count()) == 2
            await comm.disconnect()

    run(body)


@pytest.mark.django_db(transaction=True)
def test_record_container_metrics_called_with_server_containers_and_ts(clean_registry):
    server, token = make_enrolled()

    async def body():
        with mock.patch("servers.consumers.record_container_metrics") as record:
            comm = await connected_agent(server, token)
            await send_heartbeat(comm, FULL_HEARTBEAT)
            srv, containers, ts = record.call_args.args
            assert srv.pk == server.pk
            assert containers == FULL_HEARTBEAT["containers"]
            assert ts == (await db(lambda: ServerMetricSample.objects.get())).ts

            record.reset_mock()
            await send_heartbeat(comm, {"cpu_pct": 1, "containers": []})
            record.assert_not_called()
            await comm.disconnect()

    run(body)


# ---------------------------------------------------------------- /api/servers/metrics/


def test_metrics_url_is_not_swallowed():
    assert resolve(URL).func.view_class is ServerMetricsView


@pytest.mark.django_db
def test_requires_authentication():
    assert APIClient().get(URL, {"metric": "cpu_pct"}).status_code == 403


@pytest.mark.django_db
@pytest.mark.parametrize(
    "params",
    [
        {},
        {"metric": ""},
        {"metric": "id"},
        {"metric": "server_id"},
        {"metric": "ts"},
        {"metric": "mem_bytes"},  # site-only metric
        {"metric": "cpu_pct; DROP TABLE servers_server"},
        {"metric": "cpu_pct", "range": "2h"},
        {"metric": "cpu_pct", "range": "1H"},
        {"metric": "cpu_pct", "server": "not-a-uuid"},
    ],
)
def test_invalid_params_are_400(viewer_client, params):
    assert viewer_client.get(URL, params).status_code == 400


@pytest.mark.django_db
def test_buckets_average_and_gaps(viewer_client, frozen_now):
    server = baker.make(Server, name="web-1")
    rows = [
        (at(minutes=-61), 99.0),  # before the window
        (at(seconds=-36), 10.0),  # 11:59:31 -> bucket 11:59:30
        (at(seconds=-17), 20.0),  # 11:59:50 -> bucket 11:59:30
        (at(seconds=-20), None),  # null samples don't count
        (at(seconds=-2), 40.0),  # 12:00:05 -> bucket 12:00:00
        (at(minutes=-59, seconds=-30), 7.0),  # 11:00:37 -> first bucket 11:00:30
    ]
    for ts, value in rows:
        baker.make(ServerMetricSample, server=server, ts=ts, cpu_pct=value)

    resp = viewer_client.get(URL, {"metric": "cpu_pct", "range": "1h"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["metric"] == "cpu_pct"
    assert data["range"] == "1h"
    assert data["step_seconds"] == 30
    assert data["from"] == "2026-11-14T11:00:30Z"
    assert data["to"] == "2026-11-14T12:00:07Z"
    assert len(data["series"]) == 1
    series = data["series"][0]
    assert series["id"] == str(server.id)
    assert series["name"] == "web-1"

    points = series["points"]
    assert len(points) == 120
    first_ms = epoch_ms(datetime(2026, 11, 14, 11, 0, 30, tzinfo=dt_timezone.utc))
    assert [p[0] for p in points] == [first_ms + i * 30_000 for i in range(120)]
    assert all(isinstance(p[0], int) for p in points)
    by_ts = dict((ts, value) for ts, value in points)
    assert by_ts[first_ms] == 7.0
    assert by_ts[epoch_ms(datetime(2026, 11, 14, 11, 59, 30, tzinfo=dt_timezone.utc))] == 15.0
    assert by_ts[epoch_ms(datetime(2026, 11, 14, 12, 0, 0, tzinfo=dt_timezone.utc))] == 40.0
    assert sum(1 for _, value in points if value is not None) == 3
    assert points[1][1] is None  # gap


@pytest.mark.django_db
@pytest.mark.parametrize("range_key,step", [("15m", 15), ("6h", 180), ("24h", 900), ("7d", 7200)])
def test_other_ranges(viewer_client, frozen_now, range_key, step):
    server = baker.make(Server, name="a")
    baker.make(ServerMetricSample, server=server, ts=at(seconds=-1), net_rx_bps=123.0)
    data = viewer_client.get(URL, {"metric": "net_rx_bps", "range": range_key}).json()
    assert data["step_seconds"] == step
    points = data["series"][0]["points"]
    assert len(points) <= 121
    assert points[-1][1] == 123.0
    assert all(p[0] % (step * 1000) == 0 for p in points)


@pytest.mark.django_db
def test_default_range_is_1h(viewer_client, frozen_now):
    data = viewer_client.get(URL, {"metric": "load1"}).json()
    assert data["range"] == "1h" and data["step_seconds"] == 30


@pytest.mark.django_db
@pytest.mark.parametrize(
    "metric",
    ["cpu_pct", "mem_pct", "disk_pct", "load1", "net_rx_bps", "net_tx_bps", "disk_read_bps", "disk_write_bps"],
)
def test_every_server_metric_is_queryable(viewer_client, frozen_now, metric):
    server = baker.make(Server, name="a")
    baker.make(ServerMetricSample, server=server, ts=at(seconds=-1), **{metric: 5.0})
    data = viewer_client.get(URL, {"metric": metric}).json()
    assert data["series"][0]["points"][-1][1] == 5.0


@pytest.mark.django_db
def test_server_filtering(viewer_client, frozen_now):
    b = baker.make(Server, name="bravo")
    a = baker.make(Server, name="alpha")
    c = baker.make(Server, name="charlie")
    for server, value in ((a, 1.0), (b, 2.0), (c, 3.0)):
        baker.make(ServerMetricSample, server=server, ts=at(seconds=-1), mem_pct=value)

    data = viewer_client.get(URL, {"metric": "mem_pct"}).json()
    assert [s["name"] for s in data["series"]] == ["alpha", "bravo", "charlie"]

    data = viewer_client.get(URL, {"metric": "mem_pct", "server": str(b.id)}).json()
    assert [(s["id"], s["points"][-1][1]) for s in data["series"]] == [(str(b.id), 2.0)]

    data = viewer_client.get(f"{URL}?metric=mem_pct&server={c.id}&server={a.id}").json()
    assert [s["name"] for s in data["series"]] == ["alpha", "charlie"]

    # A well-formed but unknown id just yields no series.
    data = viewer_client.get(URL, {"metric": "mem_pct", "server": "00000000-0000-0000-0000-000000000000"}).json()
    assert data["series"] == []


@pytest.mark.django_db
def test_server_without_samples_gets_all_null_series(viewer_client, frozen_now):
    baker.make(Server, name="quiet")
    data = viewer_client.get(URL, {"metric": "cpu_pct", "range": "15m"}).json()
    points = data["series"][0]["points"]
    assert points and all(value is None for _, value in points)


@pytest.mark.django_db
def test_metrics_query_count(viewer_client, frozen_now, django_assert_max_num_queries):
    servers = [baker.make(Server, name=f"s{i}") for i in range(3)]
    for server in servers:
        baker.make(ServerMetricSample, server=server, ts=at(seconds=-1), cpu_pct=1.0, _quantity=5)
    # session/user + servers + one samples query
    with django_assert_max_num_queries(3):
        viewer_client.get(URL, {"metric": "cpu_pct"})


# ---------------------------------------------------------------- retention


@pytest.mark.django_db
def test_prune_metric_samples(settings):
    settings.METRICS_RETENTION_DAYS = 7
    server = baker.make(Server, name="a")
    site = baker.make(Site, server=server, container_name="c")
    now = timezone.now()
    old_server = baker.make(ServerMetricSample, server=server, ts=now - timedelta(days=8))
    new_server = baker.make(ServerMetricSample, server=server, ts=now - timedelta(days=6))
    old_site = baker.make(SiteMetricSample, site=site, ts=now - timedelta(days=7, minutes=1))
    new_site = baker.make(SiteMetricSample, site=site, ts=now - timedelta(minutes=1))

    result = prune_metric_samples()
    assert result == {"server_samples": 1, "site_samples": 1}
    assert list(ServerMetricSample.objects.values_list("pk", flat=True)) == [new_server.pk]
    assert list(SiteMetricSample.objects.values_list("pk", flat=True)) == [new_site.pk]
    assert not ServerMetricSample.objects.filter(pk=old_server.pk).exists()
    assert not SiteMetricSample.objects.filter(pk=old_site.pk).exists()

    settings.METRICS_RETENTION_DAYS = 1
    assert prune_metric_samples() == {"server_samples": 1, "site_samples": 0}


def test_prune_is_scheduled_hourly():
    entry = next(
        e for e in django_settings.CELERY_BEAT_SCHEDULE.values() if e["task"] == "servers.tasks.prune_metric_samples"
    )
    assert entry["schedule"] == 3600.0
    assert django_settings.METRICS_RETENTION_DAYS == 7
