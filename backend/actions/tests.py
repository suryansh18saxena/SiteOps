import asyncio
import json
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from model_bakery import baker

from actions import permissions as action_permissions
from servers.models import Server

pytestmark = pytest.mark.django_db

OK_RESULT = {"ok": True, "output": "done", "error": ""}

# (url, extra body, command_type, expected agent payload, audit action, timeout)
ENDPOINTS = [
    pytest.param(
        "/api/actions/restart/",
        {"container": "client_web_1"},
        "restart_container",
        {"container": "client_web_1"},
        "restart_container",
        30,
        id="restart",
    ),
    pytest.param(
        "/api/actions/deploy/",
        {"compose_project": "clientname"},
        "compose_pull_up",
        {"compose_project": "clientname"},
        "deploy",
        120,
        id="deploy",
    ),
    pytest.param("/api/actions/nginx-reload/", {}, "nginx_reload", {}, "nginx_reload", 30, id="nginx-reload"),
    pytest.param(
        "/api/actions/rollback/",
        {"compose_project": "clientname", "target_tag": "v1.2.3"},
        "rollback",
        {"compose_project": "clientname", "target_tag": "v1.2.3"},
        "rollback",
        120,
        id="rollback",
    ),
]
endpoints = pytest.mark.parametrize("url,body,command_type,payload,action,timeout", ENDPOINTS)


@pytest.fixture
def server():
    return baker.make(Server, name="web-1")


@pytest.fixture
def admin(django_user_model):
    return baker.make(django_user_model, role="admin")


@pytest.fixture
def viewer(django_user_model):
    return baker.make(django_user_model, role="viewer")


@pytest.fixture
def send_command():
    with patch("actions.views.send_command", new_callable=AsyncMock) as mock:
        mock.return_value = dict(OK_RESULT)
        yield mock


@pytest.fixture
def log_action():
    with patch("actions.views.log_action") as mock:
        yield mock


@pytest.fixture
def step_up():
    """Step-up re-auth is owned by `accounts`; mock it as satisfied."""
    with patch.object(action_permissions.StepUpVerified, "has_permission", return_value=True) as mock:
        yield mock


@pytest.fixture
def admin_client(client, admin, step_up):
    client.force_login(admin)
    return client


def post(client, url, body):
    return client.post(url, data=json.dumps(body), content_type="application/json")


# --- happy path ------------------------------------------------------------


@endpoints
def test_calls_send_command_and_returns_result(
    admin_client, server, send_command, log_action, url, body, command_type, payload, action, timeout
):
    response = post(admin_client, url, {"server_id": str(server.id), **body})

    assert response.status_code == 200
    assert response.json() == OK_RESULT
    send_command.assert_awaited_once_with(
        server_id=str(server.id), command_type=command_type, payload=payload, timeout=timeout
    )


@endpoints
def test_logs_success_to_audit(
    admin_client, admin, server, send_command, log_action, url, body, command_type, payload, action, timeout
):
    post(admin_client, url, {"server_id": str(server.id), **body})

    log_action.assert_called_once()
    kwargs = log_action.call_args.kwargs
    assert kwargs["actor"] == admin
    assert kwargs["action"] == action
    assert kwargs["server"] == server
    assert kwargs["result"] == "success"
    for value in payload.values():
        assert value in kwargs["detail"]


@endpoints
def test_agent_reported_failure_is_returned_and_audited(
    admin_client, server, send_command, log_action, url, body, command_type, payload, action, timeout
):
    failed = {"ok": False, "output": "", "error": "no such container"}
    send_command.return_value = failed

    response = post(admin_client, url, {"server_id": str(server.id), **body})

    assert response.status_code == 200
    assert response.json() == failed
    kwargs = log_action.call_args.kwargs
    assert kwargs["action"] == action
    assert kwargs["result"] == "failure"
    assert "no such container" in kwargs["detail"]


# --- authn / authz ---------------------------------------------------------


@endpoints
def test_non_admin_gets_403(
    client, viewer, step_up, server, send_command, log_action, url, body, command_type, payload, action, timeout
):
    client.force_login(viewer)

    response = post(client, url, {"server_id": str(server.id), **body})

    assert response.status_code == 403
    send_command.assert_not_called()
    log_action.assert_not_called()


@endpoints
def test_anonymous_is_rejected(
    client, server, send_command, log_action, url, body, command_type, payload, action, timeout
):
    response = post(client, url, {"server_id": str(server.id), **body})

    assert response.status_code == 403
    send_command.assert_not_called()


@endpoints
def test_requires_step_up(
    client, admin, server, send_command, log_action, url, body, command_type, payload, action, timeout
):
    client.force_login(admin)

    with patch.object(action_permissions.StepUpVerified, "has_permission", return_value=False) as step_up:
        response = post(client, url, {"server_id": str(server.id), **body})

    assert response.status_code == 403
    assert response.json()["code"] == "reauth_required"
    step_up.assert_called_once()
    send_command.assert_not_called()
    log_action.assert_not_called()


def test_step_up_delegates_to_accounts_permission():
    request, view = MagicMock(), MagicMock()
    delegate = MagicMock()
    delegate.return_value.has_permission.return_value = True

    with patch.object(action_permissions, "_accounts_permission", return_value=delegate) as resolve:
        assert action_permissions.StepUpVerified().has_permission(request, view) is True

    assert "FreshAuthRequired" in resolve.call_args.args
    delegate.return_value.has_permission.assert_called_once_with(request, view)

    delegate.return_value.has_permission.return_value = False
    with patch.object(action_permissions, "_accounts_permission", return_value=delegate):
        assert action_permissions.StepUpVerified().has_permission(request, view) is False


def test_step_up_fails_closed_when_accounts_has_no_step_up_class():
    with patch.object(action_permissions, "_accounts_permission", return_value=None):
        assert action_permissions.StepUpVerified().has_permission(MagicMock(), MagicMock()) is False


def test_csrf_is_enforced(admin, step_up, server, send_command, log_action):
    from django.test import Client

    client = Client(enforce_csrf_checks=True)
    client.force_login(admin)

    response = post(client, "/api/actions/nginx-reload/", {"server_id": str(server.id)})

    assert response.status_code == 403
    assert response["Content-Type"].startswith("application/json")
    send_command.assert_not_called()


def test_get_is_not_allowed(admin_client):
    assert admin_client.get("/api/actions/restart/").status_code == 405


# --- agent errors ----------------------------------------------------------


@endpoints
def test_agent_offline_returns_503(
    admin_client, admin, server, send_command, log_action, url, body, command_type, payload, action, timeout
):
    send_command.side_effect = ConnectionError("agent for server is not connected")

    response = post(admin_client, url, {"server_id": str(server.id), **body})

    assert response.status_code == 503
    assert response["Content-Type"].startswith("application/json")
    assert response.json() == {"ok": False, "error": "agent is offline", "code": "agent_offline"}
    log_action.assert_called_once()
    kwargs = log_action.call_args.kwargs
    assert (kwargs["actor"], kwargs["action"], kwargs["server"]) == (admin, action, server)
    assert kwargs["result"] == "failure"
    assert "agent offline" in kwargs["detail"]


@endpoints
def test_agent_timeout_returns_504(
    admin_client, admin, server, send_command, log_action, url, body, command_type, payload, action, timeout
):
    send_command.side_effect = asyncio.TimeoutError()

    response = post(admin_client, url, {"server_id": str(server.id), **body})

    assert response.status_code == 504
    assert response["Content-Type"].startswith("application/json")
    assert response.json()["code"] == "agent_timeout"
    log_action.assert_called_once()
    kwargs = log_action.call_args.kwargs
    assert (kwargs["actor"], kwargs["action"], kwargs["server"]) == (admin, action, server)
    assert kwargs["result"] == "failure"
    assert "did not reply" in kwargs["detail"]


def test_unexpected_send_error_returns_502(admin_client, server, send_command, log_action):
    send_command.side_effect = RuntimeError("socket blew up")

    response = post(admin_client, "/api/actions/nginx-reload/", {"server_id": str(server.id)})

    assert response.status_code == 502
    assert response.json()["code"] == "agent_error"
    assert "socket blew up" not in response.content.decode()
    assert log_action.call_args.kwargs["result"] == "failure"


def test_malformed_agent_reply_is_a_failure(admin_client, server, send_command, log_action):
    send_command.return_value = None

    response = post(admin_client, "/api/actions/nginx-reload/", {"server_id": str(server.id)})

    assert response.status_code == 200
    assert response.json()["ok"] is False
    assert log_action.call_args.kwargs["result"] == "failure"


def test_audit_failure_does_not_break_the_response(admin_client, server, send_command, log_action):
    log_action.side_effect = RuntimeError("audit db down")

    response = post(admin_client, "/api/actions/nginx-reload/", {"server_id": str(server.id)})

    assert response.status_code == 200
    assert response.json() == OK_RESULT


def test_real_registry_offline_agent(admin_client, server, log_action):
    """Unmocked send_command: no agent registered -> ConnectionError -> 503."""
    response = post(admin_client, "/api/actions/nginx-reload/", {"server_id": str(server.id)})

    assert response.status_code == 503
    assert response.json()["code"] == "agent_offline"


# --- validation ------------------------------------------------------------


@endpoints
def test_missing_server_id_is_400(
    admin_client, send_command, log_action, url, body, command_type, payload, action, timeout
):
    response = post(admin_client, url, body)

    assert response.status_code == 400
    send_command.assert_not_called()


@pytest.mark.parametrize("server_id", [str(uuid.uuid4()), "not-a-uuid", 12345])
def test_unknown_server_is_404(admin_client, send_command, log_action, server_id):
    response = post(admin_client, "/api/actions/nginx-reload/", {"server_id": server_id})

    assert response.status_code == 404
    send_command.assert_not_called()


@pytest.mark.parametrize(
    "url,body",
    [
        ("/api/actions/restart/", {}),
        ("/api/actions/restart/", {"container": ""}),
        ("/api/actions/restart/", {"container": "web; rm -rf /"}),
        ("/api/actions/restart/", {"container": "--all"}),
        ("/api/actions/restart/", {"container": ["web"]}),
        ("/api/actions/deploy/", {}),
        ("/api/actions/deploy/", {"compose_project": "../etc"}),
        ("/api/actions/rollback/", {"compose_project": "clientname"}),
        ("/api/actions/rollback/", {"target_tag": "v1"}),
        ("/api/actions/rollback/", {"compose_project": "clientname", "target_tag": "v1 && reboot"}),
    ],
)
def test_invalid_fields_are_400(admin_client, server, send_command, log_action, url, body):
    response = post(admin_client, url, {"server_id": str(server.id), **body})

    assert response.status_code == 400
    assert response.json()["ok"] is False
    send_command.assert_not_called()
    log_action.assert_not_called()


@pytest.mark.parametrize("raw", ["{not json", "[1, 2]"])
def test_bad_body_is_400(admin_client, send_command, raw):
    response = admin_client.post("/api/actions/restart/", data=raw, content_type="application/json")

    assert response.status_code == 400
    send_command.assert_not_called()
