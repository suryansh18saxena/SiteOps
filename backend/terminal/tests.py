"""Tests for the emergency raw terminal.

No pytest-asyncio in this venv: each async scenario is an ``async def body()``
driven by ``asgiref.sync.async_to_sync``. The agent (``send_command``), the
step-up check (``has_fresh_auth``) and ``audit.services.log_action`` are mocked.
"""
from contextlib import contextmanager
from unittest import mock

import pytest
from channels.db import database_sync_to_async
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from channels.routing import URLRouter
from channels.testing import WebsocketCommunicator
from django.contrib.auth.models import AnonymousUser
from django.utils import timezone
from model_bakery import baker
from rest_framework.test import APIClient

from servers.agent_registry import terminal_group
from terminal.models import TerminalSession
from terminal.routing import websocket_urlpatterns

pytestmark = pytest.mark.django_db(transaction=True)

application = URLRouter(websocket_urlpatterns)


def run(coro_fn):
    return async_to_sync(coro_fn)()


@contextmanager
def patched(fresh=True, agent_result=None, side_effect=None):
    """Mock the three cross-app dependencies; yields (send_command, log_action)."""
    send = mock.AsyncMock(
        return_value={"ok": True, "session_id": "sess-1"} if agent_result is None else agent_result,
        side_effect=side_effect,
    )
    with mock.patch("servers.agent_registry.send_command", send), mock.patch(
        "terminal.consumers.has_fresh_auth", return_value=fresh
    ), mock.patch("audit.services.log_action") as log_action:
        yield send, log_action


def communicator(server, user, session=None, headers=None):
    comm = WebsocketCommunicator(
        application, f"/ws/terminal/{server.id}/", headers=headers or []
    )
    comm.scope["user"] = user
    comm.scope["session"] = {} if session is None else session
    return comm


async def open_ready(server, user):
    comm = communicator(server, user)
    connected, _ = await comm.connect()
    assert connected
    assert await comm.receive_json_from() == {"type": "ready", "session_id": "sess-1"}
    return comm


def aget_session(**kwargs):
    return database_sync_to_async(TerminalSession.objects.get)(**kwargs)


@pytest.fixture
def server():
    return baker.make("servers.Server", name="web-1")


@pytest.fixture
def admin():
    return baker.make("accounts.User", role="admin")


@pytest.fixture
def viewer():
    return baker.make("accounts.User", role="viewer")


# ---------------------------------------------------------------- access control


def _assert_rejected(server, user, fresh, **kwargs):
    async def body():
        with patched(fresh=fresh) as (send, log_action):
            comm = communicator(server, user, **kwargs)
            connected, code = await comm.connect()
            assert connected is False
            assert code == 4403
            send.assert_not_called()
            return log_action

    log_action = run(body)
    assert TerminalSession.objects.count() == 0
    return log_action


def test_rejects_anonymous(server):
    log_action = _assert_rejected(server, AnonymousUser(), fresh=True)
    log_action.assert_not_called()


def test_rejects_non_admin_even_with_fresh_auth(server, viewer):
    log_action = _assert_rejected(server, viewer, fresh=True)
    # The denied attempt is audited.
    assert log_action.call_args.args[1] == "terminal_open"
    assert log_action.call_args.kwargs["result"] == "failure"


def test_rejects_admin_without_step_up_reauth(server, admin):
    log_action = _assert_rejected(server, admin, fresh=False)
    assert log_action.call_args.kwargs["result"] == "failure"
    assert "re-auth" in log_action.call_args.kwargs["detail"]


def test_rejects_untrusted_browser_origin(server, admin):
    _assert_rejected(
        server, admin, fresh=True, headers=[(b"origin", b"https://evil.example"), (b"host", b"localhost:8000")]
    )


def test_real_reauth_check_uses_the_asgi_session(server, admin):
    """Unmocked accounts.permissions.has_fresh_auth: stale -> reject, fresh -> accept."""

    async def attempt(session):
        send = mock.AsyncMock(return_value={"ok": True, "session_id": "sess-1"})
        with mock.patch("servers.agent_registry.send_command", send), mock.patch(
            "audit.services.log_action"
        ):
            comm = communicator(server, admin, session=session)
            connected, _ = await comm.connect()
            if connected:
                await comm.disconnect()
            return connected

    from accounts.permissions import REAUTH_SESSION_KEY

    assert async_to_sync(attempt)({}) is False
    assert async_to_sync(attempt)({REAUTH_SESSION_KEY: timezone.now().isoformat()}) is True


# ---------------------------------------------------------------- open / record


def test_connect_opens_terminal_records_session_and_audits(server, admin):
    async def body():
        with patched() as (send, log_action):
            comm = await open_ready(server, admin)

            assert send.await_args_list[0].args[:2] == (str(server.id), "open_terminal")
            session = await aget_session(session_id="sess-1")
            assert session.server_id == server.id
            assert session.opened_by_id == admin.id
            assert session.closed_at is None
            assert session.recording == ""

            log_action.assert_called_once()
            assert log_action.call_args.args[1] == "terminal_open"
            assert log_action.call_args.args[0].pk == admin.pk
            assert str(log_action.call_args.kwargs["server"]) == str(server.id)
            await comm.disconnect()

    run(body)


def test_falls_back_to_proposed_session_id_when_agent_returns_none(server, admin):
    async def body():
        with patched(agent_result={"ok": True, "output": "", "error": ""}) as (send, _):
            comm = communicator(server, admin)
            assert (await comm.connect())[0]
            ready = await comm.receive_json_from()
            proposed = send.await_args_list[0].args[2]["session_id"]
            assert ready == {"type": "ready", "session_id": proposed}
            assert (await aget_session()).session_id == proposed
            await comm.disconnect()

    run(body)


def test_terminal_data_is_forwarded_and_appended_to_recording(server, admin):
    async def body():
        with patched():
            comm = await open_ready(server, admin)
            layer = get_channel_layer()
            # Exactly what servers.AgentConsumer does with a terminal_data message.
            for chunk in ("root@web-1:~# ", "ls\r\n", "file.txt\r\n"):
                await layer.group_send(
                    terminal_group(server.id, "sess-1"),
                    {"type": "terminal.data", "session_id": "sess-1", "data": chunk},
                )
                assert await comm.receive_json_from() == {"type": "output", "data": chunk}

            # Another session's group is not ours.
            await layer.group_send(
                terminal_group(server.id, "other"), {"type": "terminal.data", "session_id": "other", "data": "nope"}
            )
            assert await comm.receive_nothing(timeout=0.1)

            session = await aget_session(session_id="sess-1")
            events = await database_sync_to_async(lambda: session.events)()
            assert [e["data"] for e in events] == ["root@web-1:~# ", "ls\r\n", "file.txt\r\n"]
            assert await database_sync_to_async(lambda: session.transcript)() == "root@web-1:~# ls\r\nfile.txt\r\n"
            await comm.disconnect()

    run(body)


def test_browser_input_is_sent_to_the_agent_not_executed_locally(server, admin):
    async def body():
        with patched() as (send, _):
            comm = await open_ready(server, admin)
            await comm.send_json_to({"type": "input", "data": "whoami\r"})
            await comm.send_to(text_data="not json")  # ignored, connection survives
            await comm.send_json_to({"type": "exec", "data": "rm -rf /"})  # unknown type ignored
            assert await comm.receive_nothing(timeout=0.2)

            calls = [c.args for c in send.await_args_list]
            assert calls[1] == (
                str(server.id), "terminal_input", {"session_id": "sess-1", "data": "whoami\r"}
            )
            assert len(calls) == 2
            await comm.disconnect()

    run(body)


def test_disconnect_closes_terminal_sets_closed_at_and_audits(server, admin):
    async def body():
        with patched() as (send, log_action):
            comm = await open_ready(server, admin)
            await comm.disconnect()

            assert send.await_args_list[-1].args == (
                str(server.id), "close_terminal", {"session_id": "sess-1"}
            )
            assert (await aget_session(session_id="sess-1")).closed_at is not None
            assert [c.args[1] for c in log_action.call_args_list] == ["terminal_open", "terminal_close"]

    run(body)


# ---------------------------------------------------------------- failure paths


def test_agent_offline_reports_error_and_records_nothing(server, admin):
    async def body():
        with patched(side_effect=ConnectionError("offline")) as (_, log_action):
            comm = communicator(server, admin)
            assert (await comm.connect())[0]
            assert (await comm.receive_json_from())["type"] == "error"
            assert (await comm.receive_output()) == {"type": "websocket.close", "code": 4502}
            assert log_action.call_args.kwargs["result"] == "failure"

    run(body)
    assert TerminalSession.objects.count() == 0


def test_agent_refusal_reports_error(server, admin):
    async def body():
        with patched(agent_result={"ok": False, "error": "pty unavailable"}):
            comm = communicator(server, admin)
            assert (await comm.connect())[0]
            assert await comm.receive_json_from() == {"type": "error", "detail": "pty unavailable"}

    run(body)
    assert TerminalSession.objects.count() == 0


def test_terminal_refused_when_audit_logging_fails(server, admin):
    async def body():
        with patched() as (send, log_action):
            log_action.side_effect = RuntimeError("audit db down")
            comm = communicator(server, admin)
            assert (await comm.connect())[0]
            assert (await comm.receive_json_from())["type"] == "error"
            assert (await comm.receive_output()) == {"type": "websocket.close", "code": 4500}
            await comm.disconnect()
            # The PTY the agent opened is torn down again.
            assert send.await_args_list[-1].args[1] == "close_terminal"

    run(body)
    assert TerminalSession.objects.get().closed_at is not None


def test_unknown_server_is_refused(admin):
    async def body():
        with patched() as (send, _):
            # workspace=None: an unsaved server that exists nowhere (no DB access from async code).
            comm = communicator(baker.prepare("servers.Server", workspace=None), admin)
            assert (await comm.connect())[0]
            assert (await comm.receive_json_from())["type"] == "error"
            send.assert_not_called()

    run(body)


# ---------------------------------------------------------------- REST


def test_preflight_requires_admin_and_fresh_auth(admin, viewer):
    client = APIClient()
    client.force_authenticate(viewer)
    assert client.get("/api/terminal/preflight/").status_code == 403

    client.force_authenticate(admin)
    with mock.patch("accounts.permissions.has_fresh_auth", return_value=False):
        resp = client.get("/api/terminal/preflight/")
    assert resp.status_code == 403
    assert resp.data["code"] == "reauth_required"

    with mock.patch("accounts.permissions.has_fresh_auth", return_value=True):
        assert client.get("/api/terminal/preflight/").status_code == 200


def test_session_api_is_admin_only_and_returns_transcript(server, admin, viewer):
    session = baker.make(TerminalSession, server=server, opened_by=admin, session_id="s1")
    session.append_output("hello\r\n")
    session.append_output("world\r\n")

    client = APIClient()
    client.force_authenticate(viewer)
    assert client.get("/api/terminal/sessions/").status_code == 403

    client.force_authenticate(admin)
    listing = client.get("/api/terminal/sessions/", {"server": str(server.id)})
    assert listing.status_code == 200
    assert [row["session_id"] for row in listing.data] == ["s1"]
    assert client.get("/api/terminal/sessions/", {"server": "not-a-uuid"}).data == []
    assert "transcript" not in listing.data[0]

    detail = client.get(f"/api/terminal/sessions/{session.pk}/")
    assert detail.data["transcript"] == "hello\r\nworld\r\n"
    assert client.delete(f"/api/terminal/sessions/{session.pk}/").status_code == 405


def test_shell_exit_from_agent_ends_the_session(server, admin):
    async def body():
        with patched() as (send, _):
            comm = await open_ready(server, admin)
            await get_channel_layer().group_send(
                terminal_group(server.id, "sess-1"),
                {"type": "terminal.data", "session_id": "sess-1", "data": "", "closed": True, "exit_code": 0},
            )
            assert await comm.receive_json_from() == {"type": "exit", "exit_code": 0}
            assert (await comm.receive_output()) == {"type": "websocket.close", "code": 1000}
            await comm.disconnect()

    run(body)
    assert TerminalSession.objects.get().closed_at is not None


def test_initial_pty_size_is_forwarded_and_clamped(server, admin):
    async def body():
        with patched() as (send, _):
            comm = WebsocketCommunicator(application, f"/ws/terminal/{server.id}/?cols=120&rows=99999")
            comm.scope["user"], comm.scope["session"] = admin, {}
            assert (await comm.connect())[0]
            await comm.receive_json_from()
            payload = send.await_args_list[0].args[2]
            assert (payload["cols"], payload["rows"]) == (120, 300)
            await comm.disconnect()

    run(body)
