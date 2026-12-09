"""Tests for the production-hardening pieces: health probe, production settings guard,
auth throttling, WebSocket origin checks and agent-connection housekeeping."""

import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest
from asgiref.sync import async_to_sync
from channels.routing import URLRouter
from channels.testing import WebsocketCommunicator
from django.core.cache import cache
from model_bakery import baker
from rest_framework.test import APIClient

import logstream.routing
import servers.routing
from servers import agent_registry, consumers
from servers.models import Server
from servers.tokens import generate_token, hash_token

BACKEND_DIR = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.django_db(transaction=True)


# --- /healthz ----------------------------------------------------------------


def test_healthz_ok(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "checks": {"database": True, "redis": True}}


def test_healthz_reports_degraded(client):
    with mock.patch("controlplane.health._cache_ok", return_value=False):
        response = client.get("/healthz")
    assert response.status_code == 503
    assert response.json()["status"] == "degraded"


# --- production settings guard --------------------------------------------------


def _load_settings(**env):
    base = {k: v for k, v in os.environ.items() if not k.startswith(("DJANGO_", "SITEOPS_", "POSTGRES_"))}
    return subprocess.run(
        [sys.executable, "-c", "import controlplane.settings"],
        cwd=BACKEND_DIR,
        env={**base, **env},
        capture_output=True,
        text=True,
    )


GOOD_PRODUCTION_ENV = {
    "SITEOPS_ENV": "production",
    "DJANGO_SECRET_KEY": "k" * 50,
    "DJANGO_ALLOWED_HOSTS": "ops.example.com",
    "POSTGRES_PASSWORD": "a-real-password",
    "SITEOPS_PUBLIC_URL": "https://ops.example.com",
}


def test_production_refuses_insecure_defaults():
    result = _load_settings(SITEOPS_ENV="production")
    assert result.returncode != 0
    assert "DJANGO_SECRET_KEY" in result.stderr
    assert "DJANGO_ALLOWED_HOSTS" in result.stderr
    assert "POSTGRES_PASSWORD" in result.stderr


def test_production_refuses_debug():
    result = _load_settings(**GOOD_PRODUCTION_ENV, DJANGO_DEBUG="true")
    assert result.returncode != 0
    assert "DJANGO_DEBUG" in result.stderr


def test_production_accepts_complete_configuration():
    result = _load_settings(**GOOD_PRODUCTION_ENV)
    assert result.returncode == 0, result.stderr


# --- auth throttling ------------------------------------------------------------


def test_login_is_throttled(settings):
    settings.REST_FRAMEWORK = {**settings.REST_FRAMEWORK, "DEFAULT_THROTTLE_RATES": {"auth": "3/min"}}
    cache.clear()
    client = APIClient()
    from rest_framework.throttling import ScopedRateThrottle

    with mock.patch.object(ScopedRateThrottle, "THROTTLE_RATES", {"auth": "3/min"}):
        codes = [
            client.post("/api/accounts/login/", {"username": "nobody", "password": "wrong"}, format="json").status_code
            for _ in range(5)
        ]
    cache.clear()
    assert codes[:3] == [400, 400, 400]
    assert codes[3:] == [429, 429]


# --- log WebSocket: origin + container name ---------------------------------------


def _log_socket_connects(container="web_1", headers=None) -> bool:
    application = URLRouter(logstream.routing.websocket_urlpatterns)
    server = baker.make(Server)
    user = baker.make("accounts.User")

    async def scenario():
        communicator = WebsocketCommunicator(
            application, f"/ws/logs/{server.id}/{container}/", headers=headers or []
        )
        communicator.scope["user"] = user
        with mock.patch("servers.agent_registry.send_command", side_effect=ConnectionError):
            connected, _ = await communicator.connect()
            if connected:
                await communicator.disconnect()
        return connected

    return async_to_sync(scenario)()


def test_log_socket_rejects_cross_site_origin():
    headers = [(b"origin", b"https://evil.example"), (b"host", b"ops.example.com")]
    assert _log_socket_connects(headers=headers) is False


def test_log_socket_accepts_same_origin():
    headers = [(b"origin", b"https://ops.example.com"), (b"host", b"ops.example.com")]
    assert _log_socket_connects(headers=headers) is True


def test_log_socket_rejects_bad_container_name():
    assert _log_socket_connects(container="--since=0") is False


# --- agent WebSocket housekeeping ---------------------------------------------------


@pytest.fixture
def _registry():
    agent_registry._connections.clear()
    yield
    agent_registry._connections.clear()


def _agent_socket(server):
    application = URLRouter(servers.routing.websocket_urlpatterns)
    return WebsocketCommunicator(application, f"/ws/agent/{server.id}/")


def test_unregistered_agent_socket_is_dropped(_registry):
    server = baker.make(Server)

    async def scenario():
        communicator = _agent_socket(server)
        connected, _ = await communicator.connect()
        assert connected
        assert await communicator.receive_output(timeout=2) == {
            "type": "websocket.close",
            "code": consumers.CLOSE_UNAUTHORIZED,
        }

    with mock.patch.object(consumers, "REGISTER_TIMEOUT", 0.05):
        async_to_sync(scenario)()


def test_new_agent_connection_replaces_the_old_one(_registry):
    token = generate_token()
    server = baker.make(Server, auth_token_hash=hash_token(token))
    register = {"type": "register", "payload": {"auth_token": token, "hostname": "h"}}

    async def scenario():
        first = _agent_socket(server)
        await first.connect()
        await first.send_json_to(register)
        assert (await first.receive_json_from())["type"] == "registered"

        second = _agent_socket(server)
        await second.connect()
        await second.send_json_to(register)
        assert (await second.receive_json_from())["type"] == "registered"

        assert await first.receive_output(timeout=2) == {"type": "websocket.close", "code": consumers.CLOSE_REPLACED}
        await first.disconnect()
        # The superseded connection going away must not mark the server offline.
        assert agent_registry.is_online(str(server.id))
        await second.disconnect()

    async_to_sync(scenario)()
    server.refresh_from_db()
    assert server.status == Server.Status.OFFLINE  # only once the live one closed
