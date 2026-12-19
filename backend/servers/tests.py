import asyncio
from datetime import timedelta
from unittest import mock

import pytest
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from channels.routing import URLRouter
from channels.testing import WebsocketCommunicator
from django.utils import timezone
from model_bakery import baker
from rest_framework.test import APIClient

from servers import agent_registry
from servers.models import Server
from servers.routing import websocket_urlpatterns
from servers.tokens import generate_token, hash_token, token_matches

pytestmark = pytest.mark.django_db(transaction=True)

URL = "/api/servers/"


@pytest.fixture(autouse=True)
def _clean_registry():
    agent_registry._connections.clear()
    agent_registry._pending.clear()
    yield
    agent_registry._connections.clear()
    agent_registry._pending.clear()


@pytest.fixture
def admin_client():
    user = baker.make("accounts.User", role="admin")
    client = APIClient()
    client.force_authenticate(user)
    client.user = user
    return client


@pytest.fixture
def viewer_client():
    client = APIClient()
    client.force_authenticate(baker.make("accounts.User", role="viewer"))
    return client


# ---------------------------------------------------------------- REST API


def test_add_server_creates_server_and_returns_install_command(admin_client):
    with mock.patch("servers.views._log_action") as log_action:
        resp = admin_client.post(URL, {"name": "web-1"}, format="json")

    assert resp.status_code == 201, resp.content
    server = Server.objects.get(name="web-1")
    token = resp.data["enrollment_token"]

    assert resp.data["server"]["id"] == str(server.id)
    assert resp.data["install_command"] == (
        "curl -fsSL http://testserver/install.sh | "
        "$(command -v sudo) env SITEOPS_AGENT_SOURCE_URL=http://testserver/agent "
        f"bash -s -- http://testserver/ws/agent/{server.id}/ {token}"
    )
    assert resp.data["agent_ws_path"] == f"/ws/agent/{server.id}/"

    # Only the hash is stored, never the plaintext token.
    assert server.enrollment_token_hash == hash_token(token)
    assert token not in server.enrollment_token_hash
    assert server.auth_token_hash == ""
    assert server.status == Server.Status.PENDING
    assert server.created_by == admin_client.user
    assert server.enrollment_expires_at > timezone.now()
    assert server.last_metrics == {}

    log_action.assert_called_once()
    assert log_action.call_args.args[:2] == (admin_client.user, "server_add")
    assert log_action.call_args.kwargs["server"] == server


def test_add_server_uses_public_url_setting(admin_client, settings):
    settings.SITEOPS_PUBLIC_URL = "https://ops.example.com/"
    with mock.patch("servers.views._log_action"):
        resp = admin_client.post(URL, {"name": "web-1"}, format="json")
    assert resp.data["install_command"].startswith(
        "curl -fsSL https://ops.example.com/install.sh | "
        "$(command -v sudo) env SITEOPS_AGENT_SOURCE_URL=https://ops.example.com/agent bash -s -- "
    )


def test_add_server_validates_name(admin_client):
    baker.make(Server, name="dup")
    with mock.patch("servers.views._log_action"):
        assert admin_client.post(URL, {}, format="json").status_code == 400
        assert admin_client.post(URL, {"name": "  "}, format="json").status_code == 400
        assert admin_client.post(URL, {"name": "dup"}, format="json").status_code == 400
    assert Server.objects.count() == 1


def test_add_server_requires_admin(viewer_client):
    assert viewer_client.post(URL, {"name": "web-1"}, format="json").status_code == 403
    assert APIClient().post(URL, {"name": "web-1"}, format="json").status_code == 403
    assert not Server.objects.exists()


def test_list_servers(viewer_client):
    baker.make(Server, name="b", auth_token_hash="secret-hash", last_metrics={"cpu_pct": 5})
    baker.make(Server, name="a")
    resp = viewer_client.get(URL)
    assert resp.status_code == 200
    assert [s["name"] for s in resp.data] == ["a", "b"]
    assert resp.data[1]["last_metrics"] == {"cpu_pct": 5}
    for row in resp.data:
        assert "auth_token_hash" not in row and "enrollment_token_hash" not in row
    assert APIClient().get(URL).status_code == 403


def test_token_matches():
    token = generate_token()
    assert token_matches(token, hash_token(token))
    assert not token_matches("other", hash_token(token))
    assert not token_matches("", "")
    assert not token_matches(None, hash_token(token))
    assert not token_matches(123, hash_token(token))


# ---------------------------------------------------------------- AgentConsumer

application = URLRouter(websocket_urlpatterns)


def run(coro_fn):
    """Run an async test body to completion (no pytest-asyncio in this project)."""
    return async_to_sync(coro_fn)()


def aget(pk):
    from channels.db import database_sync_to_async

    return database_sync_to_async(Server.objects.get)(pk=pk)


async def connect(server):
    comm = WebsocketCommunicator(application, f"/ws/agent/{server.id}/")
    connected, _ = await comm.connect()
    assert connected
    return comm


async def register(comm, token, hostname="host-1", key="auth_token"):
    await comm.send_json_to({"type": "register", "payload": {key: token, "hostname": hostname}})
    return await comm.receive_json_from()


async def assert_closed(comm, code):
    out = await comm.receive_output()
    assert out == {"type": "websocket.close", "code": code}


async def settle(comm):
    """Wait until the consumer has processed everything sent so far."""
    assert await comm.receive_nothing(timeout=0.2)


def make_enrolled():
    token = generate_token()
    server = baker.make(Server, name="srv", auth_token_hash=hash_token(token), status="offline")
    return server, token


def test_enrollment_token_exchanged_for_auth_token_single_use():
    enroll = generate_token()
    server = baker.make(
        Server,
        name="srv",
        enrollment_token_hash=hash_token(enroll),
        enrollment_expires_at=timezone.now() + timedelta(hours=1),
    )

    async def body():
        comm = await connect(server)
        reply = await register(comm, enroll)
        assert reply["type"] == "registered"
        auth_token = reply["payload"]["auth_token"]
        assert auth_token and auth_token != enroll

        s = await aget(server.id)
        assert s.status == Server.Status.ONLINE
        assert s.hostname == "host-1"
        assert s.last_seen_at is not None
        assert s.enrollment_token_hash == ""
        assert s.enrollment_expires_at is None
        assert s.auth_token_hash == hash_token(auth_token)
        assert agent_registry.is_online(str(server.id))
        assert agent_registry.get_connection(str(server.id)).server_id == str(server.id)

        await comm.disconnect()
        assert not agent_registry.is_online(str(server.id))
        assert (await aget(server.id)).status == Server.Status.OFFLINE

        # Enrollment token is single-use.
        comm2 = await connect(server)
        await comm2.send_json_to({"type": "register", "payload": {"auth_token": enroll}})
        await assert_closed(comm2, 4401)
        assert not agent_registry.is_online(str(server.id))

        # The exchanged auth token works on reconnect and is not re-issued.
        comm3 = await connect(server)
        reply = await register(comm3, auth_token, hostname="host-2")
        assert reply == {"type": "registered", "payload": {"server_id": str(server.id)}}
        s = await aget(server.id)
        assert s.status == Server.Status.ONLINE and s.hostname == "host-2"
        await comm3.disconnect()

    run(body)


def test_enrollment_token_accepted_in_enrollment_token_field():
    enroll = generate_token()
    server = baker.make(Server, name="srv", enrollment_token_hash=hash_token(enroll))

    async def body():
        comm = await connect(server)
        reply = await register(comm, enroll, key="enrollment_token")
        assert reply["payload"]["auth_token"]
        await comm.disconnect()

    run(body)


def test_expired_enrollment_token_rejected():
    enroll = generate_token()
    server = baker.make(
        Server,
        name="srv",
        enrollment_token_hash=hash_token(enroll),
        enrollment_expires_at=timezone.now() - timedelta(minutes=1),
    )

    async def body():
        comm = await connect(server)
        await comm.send_json_to({"type": "register", "payload": {"auth_token": enroll}})
        await assert_closed(comm, 4401)
        s = await aget(server.id)
        assert s.status == Server.Status.PENDING and s.auth_token_hash == ""

    run(body)


@pytest.mark.parametrize(
    "message",
    [
        {"type": "register", "payload": {"auth_token": "wrong", "hostname": "h"}},
        {"type": "register", "payload": {"hostname": "h"}},
        {"type": "register", "payload": {"auth_token": "", "hostname": "h"}},
        {"type": "register"},
        {"type": "heartbeat", "payload": {"cpu_pct": 1}},
        {"type": "command_result", "request_id": "x", "payload": {"ok": True}},
    ],
)
def test_bad_first_message_rejected(message):
    server, _token = make_enrolled()

    async def body():
        comm = await connect(server)
        await comm.send_json_to(message)
        await assert_closed(comm, 4401)
        assert not agent_registry.is_online(str(server.id))
        assert (await aget(server.id)).status == Server.Status.OFFLINE

    run(body)


def test_blank_hashes_never_authenticate():
    """A server with no tokens set must not accept an empty/missing token."""
    server = baker.make(Server, name="srv")

    async def body():
        for payload in ({}, {"auth_token": ""}, {"auth_token": None, "enrollment_token": ""}):
            comm = await connect(server)
            await comm.send_json_to({"type": "register", "payload": payload})
            await assert_closed(comm, 4401)

    run(body)


def test_unknown_server_and_malformed_json_rejected():
    server, token = make_enrolled()

    async def body():
        comm = WebsocketCommunicator(application, "/ws/agent/00000000-0000-0000-0000-000000000001/")
        assert (await comm.connect())[0]
        await comm.send_json_to({"type": "register", "payload": {"auth_token": token}})
        await assert_closed(comm, 4401)

        for raw in ("not json", "[1, 2]"):
            comm = await connect(server)
            await comm.send_to(text_data=raw)
            await assert_closed(comm, 4400)

    run(body)


def test_heartbeat_updates_last_seen_and_metrics():
    server, token = make_enrolled()

    async def body():
        comm = await connect(server)
        await register(comm, token)
        before = (await aget(server.id)).last_seen_at

        metrics = {"cpu_pct": 12.5, "mem_pct": 40, "disk_pct": 71}
        await comm.send_json_to({"type": "heartbeat", "payload": metrics})
        await settle(comm)

        s = await aget(server.id)
        assert s.last_metrics == metrics
        assert s.last_seen_at >= before
        assert s.status == Server.Status.ONLINE
        await comm.disconnect()

    run(body)


def test_docker_event_calls_sitesapp_service():
    server, token = make_enrolled()
    payload = {
        "event": "start",
        "container_id": "abc123",
        "container_name": "client_web_1",
        "labels": {"siteops.managed": "true"},
    }

    async def body():
        with mock.patch("servers.consumers.handle_docker_event") as handler:
            comm = await connect(server)
            await register(comm, token)
            await comm.send_json_to({"type": "docker_event", "payload": payload})
            await settle(comm)

            handler.assert_called_once()
            srv, event_type, got_payload = handler.call_args.args
            assert isinstance(srv, Server) and srv.pk == server.pk
            assert event_type == "start"
            assert got_payload == payload

            # A failure inside discovery must not kill the agent connection.
            handler.side_effect = RuntimeError("boom")
            await comm.send_json_to({"type": "docker_event", "payload": payload})
            await settle(comm)
            assert agent_registry.is_online(str(server.id))
            await comm.send_json_to({"type": "heartbeat", "payload": {"cpu_pct": 1}})
            await settle(comm)
            assert (await aget(server.id)).last_metrics == {"cpu_pct": 1}
            await comm.disconnect()

    run(body)


def test_send_command_round_trip_via_command_result():
    server, token = make_enrolled()
    sid = str(server.id)

    async def body():
        comm = await connect(server)
        await register(comm, token)

        task = asyncio.ensure_future(
            agent_registry.send_command(sid, "restart_container", {"container": "web"}, timeout=5)
        )
        command = await comm.receive_json_from()
        assert command["type"] == "restart_container"
        assert command["payload"] == {"container": "web"}

        result = {"ok": True, "output": "restarted", "error": ""}
        await comm.send_json_to(
            {"type": "command_result", "request_id": command["request_id"], "payload": result}
        )
        assert await task == result
        await comm.disconnect()

        with pytest.raises(ConnectionError):
            await agent_registry.send_command(sid, "nginx_reload")

    run(body)


def test_command_result_calls_registry():
    server, token = make_enrolled()

    async def body():
        comm = await connect(server)
        await register(comm, token)
        with mock.patch("servers.consumers.agent_registry.resolve_command_result") as resolve:
            await comm.send_json_to(
                {"type": "command_result", "request_id": "req-1", "payload": {"ok": False, "error": "x"}}
            )
            await comm.send_json_to({"type": "command_result", "payload": {"ok": True}})
            await settle(comm)
        resolve.assert_called_once_with(str(server.id), "req-1", {"ok": False, "error": "x"})
        await comm.disconnect()

    run(body)


def test_log_chunk_and_terminal_data_fan_out_to_groups():
    server, token = make_enrolled()

    async def body():
        layer = get_channel_layer()
        logs_channel = await layer.new_channel()
        term_channel = await layer.new_channel()
        await layer.group_add(f"logs_{server.id}", logs_channel)
        await layer.group_add(agent_registry.terminal_group(server.id, "sess-42"), term_channel)

        comm = await connect(server)
        await register(comm, token)

        # A stray "type" key in the payload must not hijack the group handler name.
        await comm.send_json_to(
            {"type": "log_chunk", "payload": {"container": "web", "lines": ["a", "b"], "type": "x"}}
        )
        await comm.send_json_to(
            {"type": "terminal_data", "payload": {"session_id": "sess-42", "data": "ls\r\n"}}
        )
        # Invalid group names are dropped rather than crashing the consumer.
        await comm.send_json_to(
            {"type": "terminal_data", "payload": {"session_id": "bad id!", "data": "x"}}
        )
        await comm.send_json_to({"type": "terminal_data", "payload": {"data": "x"}})
        await settle(comm)

        assert await asyncio.wait_for(layer.receive(logs_channel), 1) == {
            "type": "log.chunk",
            "container": "web",
            "lines": ["a", "b"],
        }
        assert await asyncio.wait_for(layer.receive(term_channel), 1) == {
            "type": "terminal.data",
            "session_id": "sess-42",
            "data": "ls\r\n",
        }
        assert agent_registry.is_online(str(server.id))
        await comm.disconnect()

    run(body)


def test_handlers_call_group_send_with_contract_shape():
    """Unit-level check of the exact group/message convention from CONTRACTS.md."""
    from servers.consumers import AgentConsumer

    consumer = AgentConsumer()
    consumer.server_id = "sid"
    consumer.channel_layer = mock.Mock()
    consumer.channel_layer.group_send = mock.AsyncMock()

    async def body():
        await consumer.handle_log_chunk({"container": "c", "lines": ["l"]})
        await consumer.handle_terminal_data({"session_id": "s1", "data": "d"})

    run(body)
    assert consumer.channel_layer.group_send.await_args_list == [
        mock.call("logs_sid", {"type": "log.chunk", "container": "c", "lines": ["l"]}),
        mock.call(agent_registry.terminal_group("sid", "s1"), {"type": "terminal.data", "session_id": "s1", "data": "d"}),
    ]


def test_stale_connection_disconnect_does_not_unregister_new_one():
    server, token = make_enrolled()
    sid = str(server.id)

    async def body():
        old = await connect(server)
        await register(old, token)
        new = await connect(server)
        await register(new, token)
        current = agent_registry.get_connection(sid)

        await old.disconnect()
        assert agent_registry.get_connection(sid) is current
        assert (await aget(server.id)).status == Server.Status.ONLINE

        await new.disconnect()
        assert not agent_registry.is_online(sid)
        assert (await aget(server.id)).status == Server.Status.OFFLINE

    run(body)


def test_unknown_message_type_ignored():
    server, token = make_enrolled()

    async def body():
        comm = await connect(server)
        await register(comm, token)
        await comm.send_json_to({"type": "exec_shell", "payload": {"cmd": "rm -rf /"}})
        await settle(comm)
        assert agent_registry.is_online(str(server.id))
        await comm.disconnect()

    run(body)


def test_agent_files_are_served_publicly(client):
    for url in ("/install.sh", "/agent/main.py", "/agent/requirements.txt"):
        resp = client.get(url)
        assert resp.status_code == 200, url
        assert resp.content
    assert client.get("/agent/venv").status_code == 404
    assert client.get("/agent/..%2Fbackend%2Fmanage.py").status_code == 404
