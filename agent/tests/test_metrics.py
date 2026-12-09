"""Heartbeat metrics: host sampler, container sampler, rate/CPU math, failure isolation.

No Docker daemon: docker-py objects are MagicMocks, psutil counters are monkeypatched.
"""

import asyncio
import json
import threading
import time
from collections import namedtuple
from unittest.mock import MagicMock

import psutil
import pytest

import main
from main import Agent, Config, ContainerSampler, HostSampler, compute_rate, docker_cpu_pct

HOST_KEYS = {
    "cpu_pct", "mem_pct", "disk_pct",
    "load1", "load5", "load15",
    "mem_total_bytes", "mem_used_bytes",
    "disk_total_bytes", "disk_used_bytes",
    "net_rx_bps", "net_tx_bps",
    "disk_read_bps", "disk_write_bps",
    "uptime_s", "cpu_count",
    "containers",
}
CONTAINER_KEYS = {
    "name", "id", "status", "health", "restart_count",
    "cpu_pct", "mem_bytes", "mem_limit_bytes", "mem_pct", "net_rx_bps", "net_tx_bps",
}

NetIO = namedtuple("NetIO", "bytes_sent bytes_recv")
DiskIO = namedtuple("DiskIO", "read_bytes write_bytes")


class FakeClock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


def stats_doc(cpu_total, system_total, rx=0, tx=0, usage=200, inactive=50, limit=1000, online=4, pre=None):
    return {
        "cpu_stats": {
            "cpu_usage": {"total_usage": cpu_total},
            "system_cpu_usage": system_total,
            "online_cpus": online,
        },
        "precpu_stats": pre or {"cpu_usage": {"total_usage": 0}},  # one-shot: no previous sample
        "memory_stats": {"usage": usage, "limit": limit, "stats": {"inactive_file": inactive}},
        "networks": {"eth0": {"rx_bytes": rx, "tx_bytes": tx}},
    }


def container(name="acme_web_1", status="running", labels=None, stats=None, health="healthy", restarts=2, cid=None):
    c = MagicMock()
    c.name = name
    c.id = cid or (name + "-id")
    c.status = status
    c.labels = {"siteops.managed": "true"} if labels is None else labels
    state = {"Status": status}
    if health is not None:
        state["Health"] = {"Status": health}
    c.attrs = {"State": state, "RestartCount": restarts}
    if isinstance(stats, list):
        c.stats.side_effect = list(stats)
    elif stats is not None:
        c.stats.return_value = stats
    return c


def docker_with(*containers):
    client = MagicMock()
    client.containers.list.return_value = list(containers)
    return client


def make_agent(tmp_path, docker_client, **overrides):
    config = Config(
        url="ws://control-plane.test/ws/agent/",
        enrollment_token="enroll-token",
        hostname="web-01",
        state_dir=str(tmp_path / "state"),
        heartbeat_interval=overrides.pop("heartbeat_interval", 3600),
        **overrides,
    )
    return Agent(config, docker_client=docker_client)


# -- pure math ---------------------------------------------------------------


def test_compute_rate():
    assert compute_rate(None, 100, 10) is None  # first sample
    assert compute_rate(100, 1100, 10) == 100.0
    assert compute_rate(100, 100, 10) == 0.0
    assert compute_rate(500, 100, 10) is None  # counter reset
    assert compute_rate(100, 200, 0) is None
    assert compute_rate(100, None, 10) is None
    assert compute_rate("100", 200, 10) is None


def test_docker_cpu_formula():
    # 0.2s of CPU over 4s of system time on 4 CPUs -> 20%
    assert docker_cpu_pct(200_000_000, 4_000_000_000, 4) == 20.0
    assert docker_cpu_pct(1, 4, 2) == 50.0
    assert docker_cpu_pct(1, 4, None) == 25.0  # unknown CPU count -> 1
    assert docker_cpu_pct(1, 0, 4) is None
    assert docker_cpu_pct(-1, 4, 4) is None  # counter reset
    assert docker_cpu_pct(None, 4, 4) is None


# -- host sampler ------------------------------------------------------------


@pytest.fixture
def fake_counters(monkeypatch):
    state = {
        "net": {"lo": NetIO(10**9, 10**9), "eth0": NetIO(bytes_sent=2000, bytes_recv=1000), "docker0": NetIO(555, 555),
                "veth12ab": NetIO(777, 777), "br-1234": NetIO(999, 999), "wlan0": NetIO(0, 0)},
        "disk": DiskIO(5000, 6000),
    }
    monkeypatch.setattr(psutil, "net_io_counters", lambda pernic=False: dict(state["net"]))
    monkeypatch.setattr(psutil, "disk_io_counters", lambda: state["disk"])
    return state


def test_host_sample_shape(fake_counters):
    sample = HostSampler().sample()
    assert set(sample) == HOST_KEYS - {"containers"}
    for key in ("cpu_pct", "mem_pct", "disk_pct"):
        assert isinstance(sample[key], float)
    for key in ("mem_total_bytes", "mem_used_bytes", "disk_total_bytes", "disk_used_bytes", "uptime_s"):
        assert isinstance(sample[key], float) and sample[key] >= 0
    assert sample["mem_used_bytes"] <= sample["mem_total_bytes"]
    assert isinstance(sample["cpu_count"], int) and sample["cpu_count"] >= 1
    assert isinstance(sample["load1"], float)
    json.dumps(sample)


def test_host_rates_first_sample_null_then_correct(fake_counters):
    clock = FakeClock()
    sampler = HostSampler(clock=clock)
    first = sampler.sample()
    for key in ("net_rx_bps", "net_tx_bps", "disk_read_bps", "disk_write_bps"):
        assert first[key] is None

    clock.now += 10
    fake_counters["net"]["eth0"] = NetIO(bytes_sent=2000 + 500, bytes_recv=1000 + 1000)
    fake_counters["net"]["wlan0"] = NetIO(bytes_sent=500, bytes_recv=1000)
    # Loopback and Docker's virtual interfaces are ignored.
    fake_counters["net"]["lo"] = NetIO(2 * 10**9, 2 * 10**9)
    fake_counters["net"]["veth12ab"] = NetIO(10**6, 10**6)
    fake_counters["disk"] = DiskIO(read_bytes=5000 + 300, write_bytes=6000 + 3000)
    second = sampler.sample()
    assert second["net_rx_bps"] == 200.0  # (1000 + 1000) / 10
    assert second["net_tx_bps"] == 100.0  # (500 + 500) / 10
    assert second["disk_read_bps"] == 30.0
    assert second["disk_write_bps"] == 300.0

    # Counter reset (e.g. NIC re-created) -> null, not a negative rate.
    clock.now += 10
    fake_counters["net"]["eth0"] = NetIO(0, 0)
    fake_counters["net"]["wlan0"] = NetIO(0, 0)
    third = sampler.sample()
    assert third["net_rx_bps"] is None and third["net_tx_bps"] is None
    assert third["disk_read_bps"] == 0.0


def test_host_sample_survives_missing_disk_counters(monkeypatch, fake_counters):
    monkeypatch.setattr(psutil, "disk_io_counters", lambda: None)
    monkeypatch.setattr(main.os, "getloadavg", MagicMock(side_effect=OSError("no loadavg")))
    sample = HostSampler().sample()
    assert sample["disk_read_bps"] is None and sample["load1"] is None
    assert isinstance(sample["cpu_pct"], float)


# -- container sampler -------------------------------------------------------


def test_container_first_sample_null_then_docker_formula():
    clock = FakeClock()
    c = container(stats=[
        stats_doc(cpu_total=1_000_000_000, system_total=100_000_000_000, rx=1000, tx=500),
        stats_doc(cpu_total=1_200_000_000, system_total=104_000_000_000, rx=31000, tx=2000),
    ])
    sampler = ContainerSampler(clock=clock)

    [first] = sampler.collect(docker_with(c))
    assert set(first) == CONTAINER_KEYS
    assert first["name"] == "acme_web_1" and first["id"] == "acme_web_1-id"
    assert first["status"] == "running" and first["health"] == "healthy" and first["restart_count"] == 2
    assert first["cpu_pct"] is None
    assert first["net_rx_bps"] is None and first["net_tx_bps"] is None
    assert first["mem_bytes"] == 150.0  # usage - inactive_file
    assert first["mem_limit_bytes"] == 1000.0
    assert first["mem_pct"] == 15.0
    c.stats.assert_called_with(stream=False, one_shot=True)

    clock.now += 15
    [second] = sampler.collect(docker_with(c))
    # 0.2e9 / 4e9 * 4 cpus * 100
    assert second["cpu_pct"] == 20.0
    assert second["net_rx_bps"] == 2000.0  # 30000 / 15
    assert second["net_tx_bps"] == 100.0  # 1500 / 15


def test_container_counter_reset_gives_null():
    clock = FakeClock()
    c = container(stats=[stats_doc(10**9, 10**11, rx=5000), stats_doc(10**6, 10**11 + 10**9, rx=10)])
    sampler = ContainerSampler(clock=clock)
    sampler.collect(docker_with(c))
    clock.now += 15
    [entry] = sampler.collect(docker_with(c))
    assert entry["cpu_pct"] is None and entry["net_rx_bps"] is None


def test_container_falls_back_to_two_sample_stats_on_old_api():
    from docker.errors import InvalidVersion

    pre = {"cpu_usage": {"total_usage": 1_000_000_000}, "system_cpu_usage": 100_000_000_000}
    c = container()
    c.stats.side_effect = [InvalidVersion("one_shot needs 1.41"), stats_doc(1_100_000_000, 102_000_000_000, online=2, pre=pre)]
    [entry] = ContainerSampler().collect(docker_with(c))
    assert c.stats.call_args_list[-1].kwargs == {"stream": False}
    assert entry["cpu_pct"] == 10.0  # 0.1e9 / 2e9 * 2 * 100


def test_stopped_and_failing_containers_still_reported():
    stopped = container("acme_worker_1", status="exited", health=None, restarts=7)
    broken = container("acme_db_1")
    broken.stats.side_effect = RuntimeError("daemon hiccup")
    entries = ContainerSampler().collect(docker_with(stopped, broken))
    by_name = {e["name"]: e for e in entries}
    assert by_name["acme_worker_1"]["status"] == "exited"
    assert by_name["acme_worker_1"]["health"] is None
    assert by_name["acme_worker_1"]["restart_count"] == 7
    stopped.stats.assert_not_called()
    assert by_name["acme_db_1"]["cpu_pct"] is None and by_name["acme_db_1"]["mem_bytes"] is None


def test_managed_only_filtering():
    managed = container("acme_web_1", stats=stats_doc(1, 1))
    unmanaged = container("random_db", labels={}, stats=stats_doc(1, 1))
    client = docker_with(managed, unmanaged)

    entries = ContainerSampler(managed_only=True).collect(client)
    assert [e["name"] for e in entries] == ["acme_web_1"]
    assert client.containers.list.call_args.kwargs["filters"] == {"label": "siteops.managed=true"}

    entries = ContainerSampler(managed_only=False).collect(client)
    assert sorted(e["name"] for e in entries) == ["acme_web_1", "random_db"]
    assert client.containers.list.call_args.kwargs["filters"] == {}


def test_garbage_from_docker_is_json_safe():
    c = MagicMock()  # every attribute is a MagicMock, stats() returns a MagicMock
    c.labels = {"siteops.managed": "true"}
    c.status = "running"
    [entry] = ContainerSampler().collect(docker_with(c))
    json.dumps(entry)
    assert entry["cpu_pct"] is None and entry["health"] is None and entry["restart_count"] is None


def test_container_state_forgotten_when_container_disappears():
    clock = FakeClock()
    sampler = ContainerSampler(clock=clock)
    sampler.collect(docker_with(container(stats=stats_doc(1, 1))))
    assert "acme_web_1-id" in sampler._previous
    sampler.collect(docker_with())
    assert sampler._previous == {}


# -- the heartbeat itself ----------------------------------------------------


def run_heartbeats(agent, count=1, timeout=5.0):
    """Run heartbeat_loop against a recording `send` until `count` heartbeats went out."""
    sent = []

    async def fake_send(message_type, payload, request_id=None, ws=None):
        sent.append((message_type, json.loads(json.dumps(payload))))

    agent.send = fake_send

    async def _run():
        task = asyncio.ensure_future(agent.heartbeat_loop())
        deadline = time.monotonic() + timeout
        while len(sent) < count and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(_run())
    assert len(sent) >= count, "heartbeat not sent"
    return [payload for kind, payload in sent if kind == "heartbeat"]


def test_heartbeat_payload_shape(tmp_path):
    c = container(stats=[stats_doc(10**9, 10**11, rx=0), stats_doc(2 * 10**9, 2 * 10**11, rx=15000)])
    agent = make_agent(tmp_path, docker_with(c), heartbeat_interval=0.05)
    first, second = run_heartbeats(agent, count=2)[:2]

    assert set(first) == HOST_KEYS
    assert isinstance(first["cpu_pct"], float)
    assert first["net_rx_bps"] is None and first["disk_read_bps"] is None
    assert len(first["containers"]) == 1
    assert set(first["containers"][0]) == CONTAINER_KEYS
    assert first["containers"][0]["cpu_pct"] is None

    assert second["containers"][0]["cpu_pct"] is not None
    assert second["containers"][0]["net_rx_bps"] is not None
    assert second["net_rx_bps"] is not None and second["net_rx_bps"] >= 0


@pytest.mark.parametrize("failure", ["list_raises", "client_unavailable"])
def test_docker_failure_yields_empty_containers(tmp_path, failure):
    if failure == "list_raises":
        client = MagicMock()
        client.containers.list.side_effect = RuntimeError("Cannot connect to the Docker daemon")
        agent = make_agent(tmp_path, client)
    else:
        class NoDockerAgent(Agent):
            @property
            def docker(self):  # what docker.from_env() does with no daemon socket
                raise OSError("no docker socket")

        agent = make_agent(tmp_path, MagicMock())
        agent.__class__ = NoDockerAgent

    [payload] = run_heartbeats(agent)[:1]
    assert payload["containers"] == []
    assert isinstance(payload["cpu_pct"], float)


def test_slow_docker_cannot_delay_heartbeat(tmp_path):
    release = threading.Event()
    client = MagicMock()
    client.containers.list.side_effect = lambda **kw: (release.wait(10), [])[1]
    agent = make_agent(tmp_path, client)

    async def scenario():
        started = time.monotonic()
        first = await agent.collect_container_metrics(timeout=0.2)
        elapsed = time.monotonic() - started
        # The previous collection is still stuck: don't pile up another one.
        second = await agent.collect_container_metrics(timeout=5)
        return first, second, elapsed

    try:
        first, second, elapsed = asyncio.run(scenario())
    finally:
        release.set()
    assert first == [] and second == []
    assert elapsed < 2
    assert client.containers.list.call_count == 1


def test_heartbeat_keeps_going_after_container_errors(tmp_path):
    client = MagicMock()
    client.containers.list.side_effect = [RuntimeError("boom"), [container(stats=stats_doc(1, 1))]]
    agent = make_agent(tmp_path, client, heartbeat_interval=0.01)
    payloads = run_heartbeats(agent, count=2)
    assert payloads[0]["containers"] == []
    assert [c["name"] for c in payloads[1]["containers"]] == ["acme_web_1"]


def test_close_code_of_reads_websockets_close_frames():
    import main

    class Frame:
        code = 4403

    class Closed(Exception):
        rcvd = Frame()

    assert main.close_code_of(Closed()) == 4403
    assert main.close_code_of(ValueError("x")) is None
    assert 4401 in main.REJECTED_CLOSE_CODES and 4403 in main.REJECTED_CLOSE_CODES
