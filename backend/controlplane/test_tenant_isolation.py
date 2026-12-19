"""Cross-workspace isolation: one tenant must never see or touch another tenant's things.

Two workspaces, A and B, each with an admin, a viewer, a server called "web-1" with a
site, metric samples, an alert, an audit entry, a terminal session, a dashboard and
push subscriptions. For every endpoint and both browser WebSocket consumers, B's users
get 404 / rejection / absence from lists for A's objects, while A still can.

Every row here is built with an explicit ``workspace=`` (never the shared default
workspace that controlplane.testing gives older tests).
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from datetime import timedelta
from unittest import mock

import pytest
from asgiref.sync import async_to_sync
from channels.routing import URLRouter
from channels.testing import WebsocketCommunicator
from django.db import IntegrityError, transaction
from django.utils import timezone
from model_bakery import baker
from rest_framework.test import APIClient

from accounts.models import User, Workspace
from accounts.permissions import REAUTH_SESSION_KEY
from alerts import tasks as alert_tasks
from alerts.models import Alert, PushSubscription
from audit.models import AuditLogEntry
from audit.services import log_action
from dashboards.models import Dashboard
from servers import agent_registry
from servers.models import Server, ServerMetricSample
from servers.tokens import hash_token
from sitesapp.models import Site, SiteMetricSample
from terminal.models import TerminalSession

ACTIONS = [
    ("/api/actions/restart/", {"container": "app_web_1"}),
    ("/api/actions/deploy/", {"compose_project": "app"}),
    ("/api/actions/nginx-reload/", {}),
    ("/api/actions/rollback/", {"compose_project": "app", "target_tag": "v1"}),
]


@dataclass
class Tenant:
    workspace: Workspace
    admin: User
    viewer: User
    server: Server
    site: Site
    alert: Alert
    audit: AuditLogEntry
    session: TerminalSession
    dashboard: Dashboard
    endpoints: set


def build_tenant(name: str) -> Tenant:
    workspace = Workspace.objects.create(name=f"Workspace {name}")
    admin = baker.make(User, username=f"{name}-admin", role="admin", workspace=workspace, is_active=True)
    viewer = baker.make(User, username=f"{name}-viewer", role="viewer", workspace=workspace, is_active=True)
    server = baker.make(
        Server,
        workspace=workspace,
        name="web-1",  # the same name in both workspaces is allowed
        status=Server.Status.ONLINE,
        last_seen_at=timezone.now(),
        auth_token_hash=hash_token(f"token-{name}"),
        last_metrics={"cpu_pct": 10.0},
    )
    site = baker.make(
        Site,
        server=server,
        container_name="app_web_1",
        display_name=f"{name} app",
        domain=f"{name}.example.com",
        status=Site.Status.ACTIVE,
    )
    now = timezone.now()
    ServerMetricSample.objects.create(server=server, ts=now - timedelta(seconds=30), cpu_pct=12.0)
    SiteMetricSample.objects.create(site=site, ts=now - timedelta(seconds=30), cpu_pct=3.0)
    alert = Alert.objects.create(  # workspace derived from the server in Alert.save()
        kind=Alert.Kind.RESOURCE_THRESHOLD, key=f"{server.id}:cpu_pct", server=server, title=f"{name}: CPU"
    )
    audit = log_action(admin, "restart_container", server=server, site=site, detail=f"{name} restart")
    session = TerminalSession.objects.create(
        server=server, server_name=server.name, opened_by=admin, session_id=f"{name}-session"
    )
    session.append_output(f"secret output of {name}\r\n")
    dashboard = Dashboard.objects.create(owner=admin, name=f"{name} board", widgets=[], layouts={})
    endpoints = set()
    for user in (admin, viewer):
        endpoint = f"https://push.example.com/{name}/{user.username}"
        PushSubscription.objects.create(user=user, endpoint=endpoint, p256dh="k", auth="a")
        endpoints.add(endpoint)
    return Tenant(workspace, admin, viewer, server, site, alert, audit, session, dashboard, endpoints)


@pytest.fixture
def a(db):
    return build_tenant("a")


@pytest.fixture
def b(db):
    return build_tenant("b")


def client_for(user, fresh=True) -> APIClient:
    """A real logged-in session; `fresh` = re-authenticated just now (step-up satisfied)."""
    client = APIClient()
    client.force_login(user)
    if fresh:
        session = client.session
        session[REAUTH_SESSION_KEY] = timezone.now().isoformat()
        session.save()
    return client


def post_json(client, url, body):
    return client.post(url, data=json.dumps(body), content_type="application/json")


# ============================================================ model / constraint


@pytest.mark.django_db
def test_every_object_belongs_to_its_workspace(a, b):
    for tenant in (a, b):
        assert tenant.server.workspace == tenant.workspace
        assert tenant.alert.workspace == tenant.workspace
        assert tenant.audit.workspace == tenant.workspace
        assert tenant.session.workspace == tenant.workspace
        assert tenant.admin.workspace == tenant.workspace
    assert a.server.name == b.server.name == "web-1"


@pytest.mark.django_db
def test_server_name_is_unique_within_a_workspace_only(a, b):
    with pytest.raises(IntegrityError), transaction.atomic():
        Server.objects.create(workspace=a.workspace, name="web-1")
    resp = post_json(client_for(a.admin), "/api/servers/", {"name": "web-1"})
    assert resp.status_code == 400
    assert "name" in resp.json()
    # A brand-new workspace may still pick the name.
    c = Workspace.objects.create(name="c")
    Server.objects.create(workspace=c, name="web-1")
    assert Server.objects.filter(name="web-1").count() == 3


@pytest.mark.django_db
def test_add_server_belongs_to_the_creators_workspace(a, b):
    with mock.patch("servers.views._log_action"):
        resp = post_json(client_for(b.admin), "/api/servers/", {"name": "db-1"})
    assert resp.status_code == 201
    server = Server.objects.get(pk=resp.json()["server"]["id"])
    assert server.workspace == b.workspace
    assert "db-1" not in [s["name"] for s in client_for(a.viewer).get("/api/servers/").json()]


# ============================================================ servers


@pytest.mark.django_db
def test_server_list_and_detail(a, b):
    for tenant, other in ((a, b), (b, a)):
        client = client_for(tenant.viewer)
        assert [s["id"] for s in client.get("/api/servers/").json()] == [str(tenant.server.id)]
        assert client.get(f"/api/servers/{tenant.server.id}/").status_code == 200
        assert client.get(f"/api/servers/{other.server.id}/").status_code == 404


@pytest.mark.django_db
def test_server_disconnect_enroll_remove_of_another_workspace_is_404(a, b):
    client = client_for(b.admin)
    with mock.patch("servers.views.kick_agent") as kick:
        assert client.post(f"/api/servers/{a.server.id}/disconnect/").status_code == 404
        assert client.post(f"/api/servers/{a.server.id}/enroll/").status_code == 404
        assert client.delete(f"/api/servers/{a.server.id}/").status_code == 404
    kick.assert_not_called()
    a.server.refresh_from_db()
    assert a.server.auth_token_hash == hash_token("token-a")
    assert a.server.status == Server.Status.ONLINE

    # A itself can.
    with mock.patch("servers.views.kick_agent"):
        assert client_for(a.admin).post(f"/api/servers/{a.server.id}/disconnect/").status_code == 200


@pytest.mark.django_db
def test_server_metrics(a, b):
    client = client_for(b.viewer)
    resp = client.get("/api/servers/metrics/", {"metric": "cpu_pct", "range": "15m"})
    assert [s["id"] for s in resp.json()["series"]] == [str(b.server.id)]
    resp = client.get("/api/servers/metrics/", {"metric": "cpu_pct", "range": "15m", "server": str(a.server.id)})
    assert resp.status_code == 200
    assert resp.json()["series"] == []

    resp = client_for(a.viewer).get(
        "/api/servers/metrics/", {"metric": "cpu_pct", "range": "15m", "server": str(a.server.id)}
    )
    assert [s["id"] for s in resp.json()["series"]] == [str(a.server.id)]


# ============================================================ sites


@pytest.mark.django_db
def test_sites_dashboard(a, b):
    data = client_for(b.viewer).get("/api/sites/dashboard/").json()["servers"]
    assert [s["id"] for s in data] == [str(b.server.id)]
    assert [site["id"] for site in data[0]["sites"]] == [b.site.id]


@pytest.mark.django_db
def test_site_detail_patch_delete(a, b):
    client = client_for(b.admin)
    assert client.get(f"/api/sites/{a.site.id}/").status_code == 404
    assert client.patch(f"/api/sites/{a.site.id}/", {"display_name": "pwned"}, format="json").status_code == 404
    assert client.delete(f"/api/sites/{a.site.id}/").status_code == 404
    a.site.refresh_from_db()
    assert a.site.display_name == "a app"

    a_client = client_for(a.admin)
    assert a_client.get(f"/api/sites/{a.site.id}/").status_code == 200
    assert a_client.patch(f"/api/sites/{a.site.id}/", {"display_name": "A!"}, format="json").status_code == 200


@pytest.mark.django_db
def test_site_metrics(a, b):
    client = client_for(b.viewer)
    resp = client.get("/api/sites/metrics/", {"metric": "cpu_pct", "range": "15m"})
    assert [s["id"] for s in resp.json()["series"]] == [str(b.site.id)]
    resp = client.get("/api/sites/metrics/", {"metric": "cpu_pct", "range": "15m", "site": str(a.site.id)})
    assert resp.json()["series"] == []


# ============================================================ actions


@pytest.mark.django_db
@pytest.mark.parametrize("url,body", ACTIONS)
def test_actions_on_another_workspaces_server_are_404_and_send_nothing(a, b, url, body):
    with mock.patch("actions.views.send_command", new_callable=mock.AsyncMock) as send:
        send.return_value = {"ok": True, "output": "", "error": ""}
        resp = post_json(client_for(b.admin), url, {"server_id": str(a.server.id), **body})
        assert resp.status_code == 404
        assert resp.json()["code"] == "server_not_found"
        send.assert_not_called()

        # A's own admin can act on it.
        resp = post_json(client_for(a.admin), url, {"server_id": str(a.server.id), **body})
        assert resp.status_code == 200
        assert send.await_args.kwargs["server_id"] == str(a.server.id)


# ============================================================ alerts + push


@pytest.mark.django_db
def test_alert_list_and_counts(a, b):
    client = client_for(b.viewer)
    data = client.get("/api/alerts/", {"state": "all"}).json()
    assert [row["id"] for row in data["results"]] == [b.alert.id]
    assert data["open"] == 1 and data["unacknowledged"] == 1
    assert client.get("/api/alerts/", {"state": "all", "server": str(a.server.id)}).json()["results"] == []


@pytest.mark.django_db
def test_alert_ack_of_another_workspace_is_404(a, b):
    assert client_for(b.admin).post(f"/api/alerts/{a.alert.id}/ack/").status_code == 404
    a.alert.refresh_from_db()
    assert a.alert.acknowledged_at is None
    assert client_for(a.admin).post(f"/api/alerts/{a.alert.id}/ack/").status_code == 200


@pytest.fixture
def vapid(settings):
    settings.WEBPUSH_VAPID_PUBLIC_KEY = "public-key"
    settings.WEBPUSH_VAPID_PRIVATE_KEY = "private-key"


def pushed_endpoints(webpush) -> set:
    return {call.kwargs["subscription_info"]["endpoint"] for call in webpush.call_args_list}


@pytest.mark.django_db
def test_push_for_an_alert_in_a_reaches_only_a(a, b, vapid):
    Server.objects.filter(pk=a.server.pk).update(status=Server.Status.OFFLINE)
    with mock.patch("alerts.services.webpush") as webpush:
        alert_tasks.check_agent_disconnected()
    assert pushed_endpoints(webpush) == a.endpoints
    assert Alert.objects.get(kind=Alert.Kind.AGENT_DISCONNECTED).workspace == a.workspace

    # ... and so does the "resolved" push.
    Server.objects.filter(pk=a.server.pk).update(status=Server.Status.ONLINE)
    with mock.patch("alerts.services.webpush") as webpush:
        alert_tasks.check_agent_disconnected()
    assert pushed_endpoints(webpush) == a.endpoints
    assert "Resolved" in webpush.call_args.kwargs["data"]


@pytest.mark.django_db
def test_deactivated_users_and_users_without_workspace_get_no_push(a, vapid):
    User.objects.filter(pk=a.viewer.pk).update(is_active=False)
    loner = baker.make(User, workspace=None, username="loner")
    PushSubscription.objects.create(user=loner, endpoint="https://push.example.com/loner", p256dh="k", auth="a")
    Server.objects.filter(pk=a.server.pk).update(status=Server.Status.OFFLINE)
    with mock.patch("alerts.services.webpush") as webpush:
        alert_tasks.check_agent_disconnected()
    assert pushed_endpoints(webpush) == {f"https://push.example.com/a/{a.admin.username}"}


@pytest.mark.django_db
def test_same_hostname_in_two_workspaces_gives_each_its_own_alert(a, b, vapid):
    Site.objects.filter(pk=b.site.pk).update(domain="a.example.com")  # B watches A's hostname too
    with (
        mock.patch("alerts.services.check_http", return_value="HTTP 503") as check,
        mock.patch("alerts.services.webpush") as webpush,
    ):
        alert_tasks.check_site_http()
    check.assert_called_once_with("a.example.com")  # fetched once
    alerts = Alert.objects.filter(kind=Alert.Kind.SITE_HTTP)
    assert {(alert.workspace_id, alert.site_id) for alert in alerts} == {
        (a.workspace.id, a.site.id),
        (b.workspace.id, b.site.id),
    }
    assert pushed_endpoints(webpush) == a.endpoints | b.endpoints
    assert webpush.call_count == 4  # once per subscription, never cross-delivered

    # B stops watching it: only B's alert resolves, only B hears about it.
    Site.objects.filter(pk=b.site.pk).update(domain="")
    with (
        mock.patch("alerts.services.check_http", return_value="HTTP 503"),
        mock.patch("alerts.services.webpush") as webpush,
    ):
        alert_tasks.check_site_http()
    assert Alert.objects.get(kind=Alert.Kind.SITE_HTTP, workspace=a.workspace).resolved_at is None
    assert Alert.objects.get(kind=Alert.Kind.SITE_HTTP, workspace=b.workspace).resolved_at is not None
    assert pushed_endpoints(webpush) == b.endpoints


@pytest.mark.django_db
def test_ssl_check_keeps_workspaces_apart(a, b, vapid):
    Site.objects.filter(pk=b.site.pk).update(domain="a.example.com")
    soon = timezone.now() + timedelta(days=2)
    with (
        mock.patch("alerts.services.get_certificate_expiry", return_value=soon) as cert,
        mock.patch("alerts.services.webpush"),
    ):
        assert sorted(alert_tasks.check_ssl_expiry()) == ["a.example.com", "a.example.com"]
    cert.assert_called_once_with("a.example.com")
    assert set(Alert.objects.filter(kind=Alert.Kind.SSL_EXPIRY).values_list("workspace_id", flat=True)) == {
        a.workspace.id,
        b.workspace.id,
    }


@pytest.mark.django_db
def test_test_push_goes_to_own_subscriptions_only(a, b, vapid):
    with mock.patch("alerts.services.webpush") as webpush:
        assert client_for(b.viewer).post("/api/alerts/test/").status_code == 200
    assert pushed_endpoints(webpush) == {f"https://push.example.com/b/{b.viewer.username}"}


# ============================================================ audit


@pytest.mark.django_db
def test_audit_list(a, b):
    client = client_for(b.admin)
    ids = [row["id"] for row in client.get("/api/audit/").json()["results"]]
    assert b.audit.id in ids and a.audit.id not in ids
    assert all(
        AuditLogEntry.objects.get(pk=pk).workspace_id == b.workspace.id for pk in ids
    )
    assert client.get("/api/audit/", {"server": str(a.server.id)}).json()["results"] == []
    assert client.get("/api/audit/", {"user": str(a.admin.id)}).json()["results"] == []
    assert client.get("/api/audit/", {"user": a.admin.username}).json()["results"] == []


@pytest.mark.django_db
def test_audit_workspace_resolution(a, b):
    assert log_action(None, "agent_event", server=a.server).workspace == a.workspace
    assert log_action(None, "agent_event", server=a.server.id).workspace == a.workspace
    assert log_action(None, "site_event", site=b.site).workspace == b.workspace
    # The actor's workspace wins.
    assert log_action(b.admin, "x", server=b.server).workspace == b.workspace


@pytest.mark.django_db
def test_failed_logins_go_to_the_right_audit_log(a, b):
    APIClient().post("/api/accounts/login/", {"username": "nobody", "password": "x"}, format="json")
    APIClient().post("/api/accounts/login/", {"username": a.admin.username, "password": "wrong"}, format="json")
    unknown = AuditLogEntry.objects.get(action="login_failed", detail="username=nobody")
    assert unknown.workspace is None
    known = AuditLogEntry.objects.get(action="login_failed", detail=f"username={a.admin.username}")
    assert known.workspace == a.workspace

    a_actions = [row["detail"] for row in client_for(a.admin).get("/api/audit/").json()["results"]]
    b_actions = [row["detail"] for row in client_for(b.admin).get("/api/audit/").json()["results"]]
    assert f"username={a.admin.username}" in a_actions
    assert f"username={a.admin.username}" not in b_actions
    assert "username=nobody" not in a_actions + b_actions


# ============================================================ terminal (REST)


@pytest.mark.django_db
def test_terminal_preflight_with_server(a, b):
    assert client_for(b.admin).get("/api/terminal/preflight/", {"server": str(a.server.id)}).status_code == 404
    assert client_for(b.admin).get("/api/terminal/preflight/", {"server": "nope"}).status_code == 404
    assert client_for(a.admin).get("/api/terminal/preflight/", {"server": str(a.server.id)}).status_code == 200


@pytest.mark.django_db
def test_terminal_sessions(a, b):
    client = client_for(b.admin)
    assert [row["id"] for row in client.get("/api/terminal/sessions/").json()] == [b.session.id]
    assert client.get("/api/terminal/sessions/", {"server": str(a.server.id)}).json() == []
    assert client.get(f"/api/terminal/sessions/{a.session.id}/").status_code == 404
    detail = client_for(a.admin).get(f"/api/terminal/sessions/{a.session.id}/")
    assert detail.status_code == 200
    assert "secret output of a" in detail.json()["transcript"]


@pytest.mark.django_db
def test_terminal_session_keeps_its_workspace_after_server_removal(a, b):
    with mock.patch("servers.views.kick_agent"), mock.patch("servers.views._log_action"):
        assert client_for(a.admin).delete(f"/api/servers/{a.server.id}/").status_code == 204
    a.session.refresh_from_db()
    assert a.session.server is None and a.session.workspace == a.workspace
    assert [row["id"] for row in client_for(a.admin).get("/api/terminal/sessions/").json()] == [a.session.id]
    assert client_for(b.admin).get(f"/api/terminal/sessions/{a.session.id}/").status_code == 404


# ============================================================ users


@pytest.mark.django_db
def test_users_api_isolation(a, b):
    client = client_for(b.admin)
    usernames = [u["username"] for u in client.get("/api/accounts/users/").json()]
    assert usernames == sorted([b.admin.username, b.viewer.username])

    assert client.patch(f"/api/accounts/users/{a.viewer.id}/", {"role": "admin"}, format="json").status_code == 404
    assert client.patch(
        f"/api/accounts/users/{a.viewer.id}/", {"password": "Another-long-pass-123"}, format="json"
    ).status_code == 404
    assert client.delete(f"/api/accounts/users/{a.viewer.id}/").status_code == 404
    a.viewer.refresh_from_db()
    assert a.viewer.role == "viewer" and a.viewer.is_active

    resp = client.post(
        "/api/accounts/users/",
        {"username": "b-new", "role": "viewer", "password": "Another-long-pass-123"},
        format="json",
    )
    assert resp.status_code == 201
    assert resp.json()["workspace"] == {"id": b.workspace.id, "name": b.workspace.name}
    assert User.objects.get(username="b-new").workspace == b.workspace
    assert "b-new" not in [u["username"] for u in client_for(a.admin).get("/api/accounts/users/").json()]

    # A's admin still manages A's users.
    assert client_for(a.admin).patch(
        f"/api/accounts/users/{a.viewer.id}/", {"email": "v@a.example"}, format="json"
    ).status_code == 200


@pytest.mark.django_db
def test_usernames_are_global_and_case_insensitive(a, b):
    resp = client_for(b.admin).post(
        "/api/accounts/users/",
        {"username": a.viewer.username.upper(), "role": "viewer", "password": "Another-long-pass-123"},
        format="json",
    )
    assert resp.status_code == 400
    assert "username" in resp.json()


@pytest.mark.django_db
def test_me_shows_own_workspace(a, b):
    me = client_for(b.viewer).get("/api/accounts/me/").json()
    assert me["workspace"] == {"id": b.workspace.id, "name": "Workspace b"}


# ============================================================ workspace rename


@pytest.mark.django_db
def test_rename_own_workspace(a, b):
    resp = client_for(b.admin).patch("/api/accounts/workspace/", {"name": "  Bravo  "}, format="json")
    assert resp.status_code == 200
    assert resp.json() == {"id": b.workspace.id, "name": "Bravo"}
    a.workspace.refresh_from_db()
    b.workspace.refresh_from_db()
    assert (a.workspace.name, b.workspace.name) == ("Workspace a", "Bravo")
    entry = AuditLogEntry.objects.get(action="workspace_rename")
    assert entry.workspace == b.workspace and entry.actor == b.admin


@pytest.mark.django_db
def test_rename_workspace_rules(a):
    assert client_for(a.viewer).patch("/api/accounts/workspace/", {"name": "x"}, format="json").status_code == 403
    stale = client_for(a.admin, fresh=False).patch("/api/accounts/workspace/", {"name": "x"}, format="json")
    assert stale.status_code == 403 and stale.json()["code"] == "reauth_required"
    client = client_for(a.admin)
    assert client.patch("/api/accounts/workspace/", {"name": "   "}, format="json").status_code == 400
    assert client.patch("/api/accounts/workspace/", {"name": "x" * 101}, format="json").status_code == 400
    assert client.patch("/api/accounts/workspace/", {}, format="json").status_code == 400
    assert client.patch("/api/accounts/workspace/", {"name": "x" * 100}, format="json").status_code == 200


# ============================================================ dashboards


@pytest.mark.django_db
def test_dashboards_stay_owner_scoped(a, b):
    client = client_for(b.admin)
    assert client.get(f"/api/dashboards/{a.dashboard.id}/").status_code == 404
    assert client.patch(f"/api/dashboards/{a.dashboard.id}/", {"name": "x"}, format="json").status_code == 404
    assert client.delete(f"/api/dashboards/{a.dashboard.id}/").status_code == 404
    assert a.dashboard.id not in [d["id"] for d in client.get("/api/dashboards/").json()]
    assert client_for(a.admin).get(f"/api/dashboards/{a.dashboard.id}/").status_code == 200


# ============================================================ users without a workspace


@pytest.mark.django_db
def test_non_superuser_without_workspace_has_no_api_access(a):
    loner = baker.make(User, username="loner", role="admin", workspace=None, is_superuser=False)
    loner.set_password("Loner-long-pass-123")
    loner.save()
    client = client_for(loner)
    for url in ("/api/accounts/me/", "/api/servers/", "/api/sites/dashboard/", "/api/alerts/", "/api/audit/"):
        assert client.get(url).status_code == 403, url
    resp = APIClient().post(
        "/api/accounts/login/", {"username": "loner", "password": "Loner-long-pass-123"}, format="json"
    )
    assert resp.status_code == 403


@pytest.mark.django_db
def test_superuser_without_workspace_sees_nothing(a):
    root = baker.make(User, username="root", role="admin", workspace=None, is_superuser=True, is_staff=True)
    client = client_for(root)
    assert client.get("/api/accounts/me/").json()["workspace"] is None
    assert client.get("/api/servers/").json() == []
    assert client.get(f"/api/servers/{a.server.id}/").status_code == 404
    assert client.get("/api/accounts/users/").json() == []


@pytest.mark.django_db
def test_createsuperuser_joins_the_oldest_workspace():
    Workspace.objects.all().delete()
    first = User.objects.create_superuser("root1", "r@example.com", "x")
    assert first.workspace.name == "Default" and first.role == "admin"
    second = User.objects.create_superuser("root2", "r@example.com", "x")
    assert second.workspace == first.workspace


# ============================================================ agent side channels


def test_terminal_output_groups_are_bound_to_their_server():
    assert agent_registry.terminal_group("server-a", "s1") != agent_registry.terminal_group("server-b", "s1")
    assert len(agent_registry.terminal_group("x" * 36, "y" * 80)) < 100  # Channels group-name limit


def test_command_result_from_another_servers_agent_is_ignored():
    async def body():
        connection = mock.Mock(send_json=mock.AsyncMock())
        agent_registry.register("server-b", connection)
        try:
            task = asyncio.ensure_future(agent_registry.send_command("server-b", "get_logs", {}, timeout=1))
            await asyncio.sleep(0)
            request_id = connection.send_json.await_args.args[0]["request_id"]
            # A's agent replies to B's command: dropped.
            agent_registry.resolve_command_result("server-a", request_id, {"ok": True, "output": "forged"})
            await asyncio.sleep(0)
            assert not task.done()
            agent_registry.resolve_command_result("server-b", request_id, {"ok": True, "output": "real"})
            assert (await task)["output"] == "real"
        finally:
            agent_registry.unregister("server-b")

    async_to_sync(body)()


# ============================================================ WebSocket consumers


def _ws_application():
    import logstream.routing
    import terminal.routing

    return URLRouter(terminal.routing.websocket_urlpatterns + logstream.routing.websocket_urlpatterns)


def _communicator(path, user):
    comm = WebsocketCommunicator(_ws_application(), path)
    comm.scope["user"] = user
    comm.scope["session"] = {REAUTH_SESSION_KEY: timezone.now().isoformat()}
    return comm


@pytest.mark.django_db(transaction=True)
def test_terminal_consumer_refuses_another_workspaces_server():
    a, b = build_tenant("a"), build_tenant("b")
    send = mock.AsyncMock(return_value={"ok": True, "session_id": "new-session"})

    async def body():
        with mock.patch("servers.agent_registry.send_command", send):
            # Exactly what an id that doesn't exist gets (no way to probe ids): the
            # socket is closed with 4404 before anything reaches the agent.
            comm = _communicator(f"/ws/terminal/{a.server.id}/", b.admin)
            assert (await comm.connect())[0]
            assert (await comm.receive_json_from()) == {"type": "error", "detail": "Unknown server."}
            assert (await comm.receive_output()) == {"type": "websocket.close", "code": 4404}
            send.assert_not_called()

            # A's admin gets a terminal on A's server.
            comm = _communicator(f"/ws/terminal/{a.server.id}/", a.admin)
            assert (await comm.connect())[0]
            assert (await comm.receive_json_from()) == {"type": "ready", "session_id": "new-session"}
            assert send.await_args_list[0].args[:2] == (str(a.server.id), "open_terminal")
            await comm.disconnect()

    async_to_sync(body)()
    assert not TerminalSession.objects.filter(opened_by=b.admin, server=a.server).exists()
    new = TerminalSession.objects.get(session_id="new-session")
    assert new.workspace == a.workspace and new.opened_by == a.admin


@pytest.mark.django_db(transaction=True)
def test_terminal_output_of_a_is_not_delivered_to_bs_agent_group():
    """B's agent sending terminal_data with A's session id can't reach A's browser."""
    a, b = build_tenant("a"), build_tenant("b")
    send = mock.AsyncMock(return_value={"ok": True, "session_id": "shared-id"})

    async def body():
        from channels.layers import get_channel_layer

        with mock.patch("servers.agent_registry.send_command", send):
            comm = _communicator(f"/ws/terminal/{a.server.id}/", a.admin)
            assert (await comm.connect())[0]
            await comm.receive_json_from()  # ready
            layer = get_channel_layer()
            # What B's AgentConsumer would send for session "shared-id".
            await layer.group_send(
                agent_registry.terminal_group(str(b.server.id), "shared-id"),
                {"type": "terminal.data", "session_id": "shared-id", "data": "injected"},
            )
            assert await comm.receive_nothing(timeout=0.1)
            await layer.group_send(
                agent_registry.terminal_group(str(a.server.id), "shared-id"),
                {"type": "terminal.data", "session_id": "shared-id", "data": "real"},
            )
            assert (await comm.receive_json_from()) == {"type": "output", "data": "real"}
            await comm.disconnect()

    async_to_sync(body)()


@pytest.mark.django_db(transaction=True)
def test_log_consumer_refuses_another_workspaces_server():
    a, b = build_tenant("a"), build_tenant("b")
    send = mock.AsyncMock(return_value={"ok": True, "output": ["a's log line"]})

    async def body():
        with mock.patch("servers.agent_registry.send_command", send):
            for user in (b.admin, b.viewer):
                comm = _communicator(f"/ws/logs/{a.server.id}/app_web_1/", user)
                connected, code = await comm.connect()
                assert connected is False and code == 4404
            send.assert_not_called()

            comm = _communicator(f"/ws/logs/{a.server.id}/app_web_1/", a.viewer)
            assert (await comm.connect())[0]
            message = await comm.receive_json_from()
            assert message["lines"] == ["a's log line"]
            await comm.disconnect()

    async_to_sync(body)()


@pytest.mark.django_db(transaction=True)
def test_ws_user_without_workspace_is_refused():
    a = build_tenant("a")
    loner = baker.make(User, role="admin", workspace=None)
    send = mock.AsyncMock()

    async def body():
        with mock.patch("servers.agent_registry.send_command", send):
            comm = _communicator(f"/ws/logs/{a.server.id}/app_web_1/", loner)
            assert (await comm.connect()) == (False, 4404)
            comm = _communicator(f"/ws/terminal/{a.server.id}/", loner)
            assert (await comm.connect())[0]
            assert (await comm.receive_json_from()) == {"type": "error", "detail": "Unknown server."}
            send.assert_not_called()

    async_to_sync(body)()
