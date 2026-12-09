import uuid

import pytest
from django.contrib.auth.models import AnonymousUser
from model_bakery import baker
from rest_framework.test import APIClient

from audit.models import AppendOnlyError, AuditLogEntry
from audit.services import alog_action, log_action

pytestmark = pytest.mark.django_db

URL = "/api/audit/"


@pytest.fixture
def admin():
    return baker.make("accounts.User", username="alice", role="admin")


@pytest.fixture
def viewer():
    return baker.make("accounts.User", username="bob", role="viewer")


@pytest.fixture
def server():
    return baker.make("servers.Server", name="web-1")


@pytest.fixture
def site(server):
    return baker.make("sitesapp.Site", server=server, container_name="client_web_1")


def client_for(user):
    client = APIClient()
    client.force_authenticate(user=user)
    return client


# --- log_action -----------------------------------------------------------


def test_log_action_creates_row_with_all_fields(admin, server, site):
    entry = log_action(admin, "restart_container", server=server, site=site, result="failure", detail="boom")

    assert AuditLogEntry.objects.count() == 1
    row = AuditLogEntry.objects.get()
    assert row.pk == entry.pk
    assert row.actor == admin
    assert row.actor_username == "alice"
    assert row.action == "restart_container"
    assert row.server_id == server.id
    assert row.site_id == site.id
    assert row.result == "failure"
    assert row.detail == "boom"
    assert row.created_at is not None


def test_log_action_defaults(admin):
    row = log_action(admin, "login")
    assert row.server_id is None
    assert row.site_id is None
    assert row.result == "success"
    assert row.detail == ""


def test_log_action_keyword_call_as_used_by_other_apps(admin, server):
    row = log_action(actor=admin, action="nginx_reload", server=server, site=None, result="success", detail="")
    assert row.action == "nginx_reload"
    assert row.server_id == server.id


def test_log_action_system_event_has_no_actor(server):
    row = log_action(None, "agent_disconnected", server=server)
    assert row.actor is None
    assert row.actor_username == ""


def test_log_action_anonymous_user_stored_as_no_actor():
    row = log_action(AnonymousUser(), "login_failed", result="failure", detail="username=x")
    assert row.actor is None


def test_log_action_site_only_records_its_server(admin, server, site):
    row = log_action(admin, "rollback", site=site)
    assert row.site_id == site.id
    assert row.server_id == server.id


def test_log_action_accepts_raw_ids(admin):
    sid = uuid.uuid4()
    row = log_action(admin, "restart_container", server=str(sid), site=7)
    assert row.server_id == sid
    assert row.site_id == 7


def test_entry_survives_actor_deletion(viewer):
    log_action(viewer, "login")
    viewer.delete()
    row = AuditLogEntry.objects.get()
    assert row.actor is None
    assert row.actor_username == "bob"


@pytest.mark.django_db(transaction=True)
def test_alog_action_from_async_code():
    from asgiref.sync import async_to_sync

    row = async_to_sync(alog_action)(None, "terminal_open", detail="s1")
    assert AuditLogEntry.objects.get().pk == row.pk


def test_entries_are_append_only(admin):
    row = log_action(admin, "login")

    row.detail = "tampered"
    with pytest.raises(AppendOnlyError):
        row.save()
    with pytest.raises(AppendOnlyError):
        row.delete()
    with pytest.raises(AppendOnlyError):
        AuditLogEntry.objects.filter(pk=row.pk).update(detail="tampered")
    with pytest.raises(AppendOnlyError):
        AuditLogEntry.objects.all().delete()

    assert AuditLogEntry.objects.get().detail == ""


# --- list API -------------------------------------------------------------


def test_list_requires_authentication():
    assert APIClient().get(URL).status_code in (401, 403)


def test_list_forbidden_for_viewer(viewer, admin):
    log_action(admin, "login")
    assert client_for(viewer).get(URL).status_code == 403


def test_list_returns_entries_newest_first(admin, server, site):
    log_action(admin, "login")
    log_action(admin, "restart_container", server=server, site=site, result="failure", detail="boom")
    log_action(None, "agent_disconnected", server=server)

    resp = client_for(admin).get(URL)
    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] == 3
    assert [e["action"] for e in body["results"]] == ["agent_disconnected", "restart_container", "login"]

    system, restart, _login = body["results"]
    assert system["actor"] is None
    assert restart["actor"] == {"id": admin.id, "username": "alice"}
    assert restart["server_id"] == str(server.id)
    assert restart["site_id"] == site.id
    assert restart["result"] == "failure"
    assert restart["detail"] == "boom"
    assert restart["created_at"]


def test_list_is_paginated(admin):
    for _ in range(5):
        log_action(admin, "login")

    body = client_for(admin).get(URL, {"page_size": 2}).json()
    assert body["count"] == 5
    assert len(body["results"]) == 2
    assert body["next"]

    page3 = client_for(admin).get(URL, {"page_size": 2, "page": 3}).json()
    assert len(page3["results"]) == 1
    assert page3["next"] is None


def test_list_is_read_only(admin):
    client = client_for(admin)
    assert client.post(URL, {"action": "x"}, format="json").status_code == 405
    assert client.delete(URL).status_code == 405


def test_filter_by_server(admin, server):
    other = baker.make("servers.Server", name="web-2")
    log_action(admin, "restart_container", server=server)
    log_action(admin, "restart_container", server=other)
    log_action(admin, "login")

    for param in ("server", "server_id"):
        body = client_for(admin).get(URL, {param: str(server.id)}).json()
        assert body["count"] == 1
        assert body["results"][0]["server_id"] == str(server.id)


def test_filter_by_invalid_server_is_400(admin):
    assert client_for(admin).get(URL, {"server": "not-a-uuid"}).status_code == 400


def test_filter_by_action(admin, server):
    log_action(admin, "restart_container", server=server)
    log_action(admin, "login")
    log_action(admin, "login")

    body = client_for(admin).get(URL, {"action": "login"}).json()
    assert body["count"] == 2
    assert {e["action"] for e in body["results"]} == {"login"}


def test_filter_by_user_id_or_username(admin, viewer):
    log_action(admin, "login")
    log_action(viewer, "login")
    log_action(None, "agent_disconnected")

    by_id = client_for(admin).get(URL, {"user": viewer.id}).json()
    assert by_id["count"] == 1
    assert by_id["results"][0]["actor"]["username"] == "bob"

    by_name = client_for(admin).get(URL, {"user": "alice"}).json()
    assert by_name["count"] == 1
    assert by_name["results"][0]["actor"]["id"] == admin.id


def test_filters_combine(admin, viewer, server, site):
    log_action(admin, "restart_container", server=server, site=site)
    log_action(viewer, "restart_container", server=server, result="failure")
    log_action(admin, "login")

    body = client_for(admin).get(
        URL, {"server": str(server.id), "action": "restart_container", "user": admin.id}
    ).json()
    assert body["count"] == 1

    assert client_for(admin).get(URL, {"site": site.id}).json()["count"] == 1
    assert client_for(admin).get(URL, {"result": "failure"}).json()["count"] == 1
