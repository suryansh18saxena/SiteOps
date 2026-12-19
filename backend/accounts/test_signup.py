"""Public sign-up: POST /api/accounts/signup/ creates a workspace and its admin."""

import pytest
from django.core.cache import cache
from django.test import override_settings
from rest_framework.test import APIClient

from accounts.models import User, Workspace
from accounts.permissions import REAUTH_SESSION_KEY, has_fresh_auth
from audit.models import AuditLogEntry

pytestmark = pytest.mark.django_db

URL = "/api/accounts/signup/"
GOOD = {
    "workspace_name": "  Acme Ops  ",
    "username": "alice",
    "email": "alice@example.com",
    "password": "Correct-horse-battery-9",
}


def signup(client=None, **overrides):
    client = client or APIClient()
    return client, client.post(URL, {**GOOD, **overrides}, format="json")


def test_signup_is_open_by_default():
    assert APIClient().get(URL).json() == {"open": True}


def test_happy_path_creates_workspace_and_admin_and_logs_in():
    client, resp = signup()
    assert resp.status_code == 201
    user = User.objects.get(username="alice")
    assert user.role == User.Role.ADMIN
    assert user.email == "alice@example.com"
    assert user.check_password(GOOD["password"])
    assert not user.is_staff and not user.is_superuser
    assert user.workspace.name == "Acme Ops"  # trimmed
    assert Workspace.objects.filter(name="Acme Ops").count() == 1

    # Same shape as GET /me/, including the workspace.
    me = client.get("/api/accounts/me/")
    assert me.status_code == 200
    assert resp.json() == me.json()
    assert me.json()["workspace"] == {"id": user.workspace_id, "name": "Acme Ops"}
    assert me.json()["role"] == "admin"

    # Fresh auth is marked like a password login.
    assert has_fresh_auth(client.session)
    assert REAUTH_SESSION_KEY in client.session

    entry = AuditLogEntry.objects.get(action="signup")
    assert entry.actor == user and entry.workspace == user.workspace

    # The new admin starts with an empty, private world and can manage it.
    assert client.get("/api/servers/").json() == []
    assert [u["username"] for u in client.get("/api/accounts/users/").json()] == ["alice"]


def test_each_signup_gets_its_own_workspace():
    signup()
    signup(username="bob", email="bob@example.com", workspace_name="Acme Ops")
    alice, bob = User.objects.get(username="alice"), User.objects.get(username="bob")
    assert alice.workspace_id != bob.workspace_id


@pytest.mark.parametrize("taken", ["alice", "ALICE", "Alice"])
def test_duplicate_username_is_rejected_case_insensitively(taken):
    signup()
    _, resp = signup(username=taken, email="other@example.com", workspace_name="Other")
    assert resp.status_code == 400
    assert "username" in resp.json()
    assert User.objects.filter(username__iexact="alice").count() == 1
    assert not Workspace.objects.filter(name="Other").exists()


@pytest.mark.parametrize(
    "password",
    ["short1!", "password123", "12345678901", "alice-example"],
    ids=["too-short", "common", "numeric", "too-similar-to-username"],
)
def test_weak_password_is_rejected(password):
    _, resp = signup(password=password, username="alice-example")
    assert resp.status_code == 400
    assert list(resp.json()) == ["password"]
    assert not User.objects.filter(username="alice-example").exists()
    assert not Workspace.objects.filter(name="Acme Ops").exists()


@pytest.mark.parametrize("field", ["workspace_name", "username", "email", "password"])
def test_missing_fields(field):
    body = {k: v for k, v in GOOD.items() if k != field}
    resp = APIClient().post(URL, body, format="json")
    assert resp.status_code == 400
    assert field in resp.json()
    assert not User.objects.filter(username="alice").exists()


@pytest.mark.parametrize(
    "overrides, field",
    [
        ({"workspace_name": "   "}, "workspace_name"),
        ({"workspace_name": "x" * 101}, "workspace_name"),
        ({"username": "bad name!"}, "username"),
        ({"username": "x" * 151}, "username"),
        ({"email": "not-an-email"}, "email"),
        ({"email": ""}, "email"),
    ],
)
def test_invalid_fields(overrides, field):
    _, resp = signup(**overrides)
    assert resp.status_code == 400
    assert field in resp.json()
    assert not User.objects.filter(username="alice").exists()


def test_workspace_name_of_100_chars_after_trim_is_fine():
    _, resp = signup(workspace_name="  " + "x" * 100 + "  ")
    assert resp.status_code == 201
    assert resp.json()["workspace"]["name"] == "x" * 100


@override_settings(SITEOPS_ALLOW_SIGNUP=False)
def test_closed_signup():
    assert APIClient().get(URL).json() == {"open": False}
    _, resp = signup()
    assert resp.status_code == 403
    assert resp.json() == {"detail": "Sign-up is closed."}
    assert not User.objects.filter(username="alice").exists()


def test_signup_is_rate_limited_per_client_ip(settings):
    cache.clear()
    settings.REST_FRAMEWORK = {
        **settings.REST_FRAMEWORK,
        "DEFAULT_THROTTLE_RATES": {**settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"], "signup": "2/hour"},
    }
    # Every attempt counts, also a rejected one, so usernames can't be probed for free.
    assert signup(username="u1", email="u1@example.com")[1].status_code == 201
    assert signup(password="short")[1].status_code == 400
    _, resp = signup(username="u3", email="u3@example.com")
    assert resp.status_code == 429
    assert not User.objects.filter(username="u3").exists()
    # The open/closed check isn't throttled.
    assert APIClient().get(URL).status_code == 200
    cache.clear()


def test_signed_up_admin_can_log_in_again_later():
    signup()
    resp = APIClient().post("/api/accounts/login/", {"username": "alice", "password": GOOD["password"]}, format="json")
    assert resp.status_code == 200
    assert resp.json()["workspace"]["name"] == "Acme Ops"
