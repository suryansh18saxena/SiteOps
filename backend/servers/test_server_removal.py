"""Disconnecting, re-enrolling and removing servers."""

from unittest import mock

import pytest
from channels.db import database_sync_to_async
from django.utils import timezone
from model_bakery import baker
from rest_framework.test import APIClient

from accounts.permissions import REAUTH_SESSION_KEY
from audit.models import AuditLogEntry
from servers.models import Server, ServerMetricSample
from servers.tests import assert_closed, connect, make_enrolled, register, run, settle
from servers.tokens import token_matches
from sitesapp.models import Site
from terminal.models import TerminalSession

pytestmark = pytest.mark.django_db(transaction=True)


def client_for(user, fresh=True):
    client = APIClient()
    client.force_login(user)
    if fresh:
        session = client.session
        session[REAUTH_SESSION_KEY] = timezone.now().isoformat()
        session.save()
    return client


@pytest.fixture
def admin(django_user_model):
    return baker.make(django_user_model, username="boss", role="admin")


@pytest.fixture
def viewer(django_user_model):
    return baker.make(django_user_model, role="viewer")


def url(server, suffix=""):
    return f"/api/servers/{server.id}/{suffix}"


# ---------------------------------------------------------------- permissions


@pytest.mark.parametrize(
    "method,suffix",
    [("delete", ""), ("post", "disconnect/"), ("post", "enroll/")],
)
def test_viewer_cannot_disconnect_reenroll_or_remove(viewer, method, suffix):
    server, _ = make_enrolled()
    resp = getattr(client_for(viewer), method)(url(server, suffix))
    assert resp.status_code == 403
    assert Server.objects.filter(pk=server.pk).exists()


@pytest.mark.parametrize(
    "method,suffix",
    [("delete", ""), ("post", "disconnect/"), ("post", "enroll/")],
)
def test_admin_needs_fresh_reauth(admin, method, suffix):
    server, token = make_enrolled()
    resp = getattr(client_for(admin, fresh=False), method)(url(server, suffix))
    assert resp.status_code == 403
    assert resp.json()["code"] == "reauth_required"
    server.refresh_from_db()
    assert token_matches(token, server.auth_token_hash)


def test_unknown_server_is_404(admin):
    resp = client_for(admin).delete("/api/servers/00000000-0000-0000-0000-000000000009/")
    assert resp.status_code == 404


def test_get_server_detail(viewer):
    server, _ = make_enrolled()
    resp = client_for(viewer).get(url(server))
    assert resp.status_code == 200
    assert resp.json()["id"] == str(server.id)
    assert "auth_token_hash" not in resp.json()


# ---------------------------------------------------------------- remove


def test_remove_deletes_server_sites_and_metrics_but_keeps_audit_and_recordings(admin):
    server, _ = make_enrolled()
    site = baker.make(Site, server=server, container_name="web")
    baker.make(ServerMetricSample, server=server, ts=timezone.now())
    session = baker.make(TerminalSession, server=server, server_name=server.name, opened_by=admin, session_id="s1")

    with mock.patch("servers.views.kick_agent") as kick:
        resp = client_for(admin).delete(url(server))

    assert resp.status_code == 204
    kick.assert_called_once()
    assert not Server.objects.filter(pk=server.pk).exists()
    assert not Site.objects.filter(pk=site.pk).exists()
    assert not ServerMetricSample.objects.exists()

    session.refresh_from_db()
    assert session.server is None
    assert session.server_name == "srv"

    entry = AuditLogEntry.objects.get(action="server_remove")
    assert entry.server_id == server.id
    assert entry.actor == admin
    assert "srv" in entry.detail


# ---------------------------------------------------------------- disconnect / re-enroll


def test_disconnect_revokes_tokens_and_keeps_history(admin):
    server, token = make_enrolled()
    baker.make(Site, server=server, container_name="web")
    with mock.patch("servers.views.kick_agent") as kick:
        resp = client_for(admin).post(url(server, "disconnect/"))
    assert resp.status_code == 200
    kick.assert_called_once_with(server.id)
    server.refresh_from_db()
    assert server.auth_token_hash == ""
    assert server.enrollment_token_hash == ""
    assert server.status == Server.Status.OFFLINE
    assert Site.objects.filter(server=server).count() == 1
    assert AuditLogEntry.objects.filter(action="server_disconnect", server_id=server.id).exists()


def test_enroll_issues_new_install_command_and_invalidates_old_token(admin):
    server, old_token = make_enrolled()
    with mock.patch("servers.views.kick_agent"):
        resp = client_for(admin).post(url(server, "enroll/"))
    assert resp.status_code == 200
    body = resp.json()
    server.refresh_from_db()
    assert server.status == Server.Status.PENDING
    assert server.auth_token_hash == ""
    assert token_matches(body["enrollment_token"], server.enrollment_token_hash)
    assert body["enrollment_token"] in body["install_command"]
    assert not token_matches(old_token, server.auth_token_hash)


# ---------------------------------------------------------------- live agent


def test_disconnect_drops_live_agent_and_blocks_reconnect(admin):
    server, token = make_enrolled()
    client = client_for(admin)

    async def body():
        comm = await connect(server)
        await register(comm, token)
        resp = await database_sync_to_async(client.post)(url(server, "disconnect/"))
        assert resp.status_code == 200
        await assert_closed(comm, 4403)

        again = await connect(server)
        await again.send_json_to({"type": "register", "payload": {"auth_token": token, "hostname": "h"}})
        await assert_closed(again, 4401)

    run(body)
    server.refresh_from_db()
    assert server.status == Server.Status.OFFLINE


def test_heartbeat_after_revocation_closes_and_stays_offline():
    server, token = make_enrolled()

    async def body():
        comm = await connect(server)
        await register(comm, token)
        await database_sync_to_async(Server.objects.filter(pk=server.pk).update)(
            auth_token_hash="", status=Server.Status.OFFLINE
        )
        await comm.send_json_to({"type": "heartbeat", "payload": {"cpu_pct": 5}})
        await assert_closed(comm, 4403)

    run(body)
    server.refresh_from_db()
    assert server.status == Server.Status.OFFLINE
    assert not ServerMetricSample.objects.filter(server=server).exists()


def test_heartbeat_still_works_normally():
    server, token = make_enrolled()

    async def body():
        comm = await connect(server)
        await register(comm, token)
        await comm.send_json_to({"type": "heartbeat", "payload": {"cpu_pct": 5}})
        await settle(comm)
        await comm.disconnect()

    run(body)
    assert ServerMetricSample.objects.filter(server=server).count() == 1
