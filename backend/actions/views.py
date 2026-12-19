"""Allowlisted one-click actions: restart / deploy / nginx-reload / rollback.

Per CONTRACTS.md this app never talks to the agent WebSocket directly: it
calls `servers.agent_registry.send_command(...)` and then
`audit.services.log_action(...)`.

Why these are async Django views rather than DRF `APIView`s:
`send_command` parks an `asyncio.Future` that the agent's WebSocket consumer
resolves from the ASGI server's event loop. The command therefore has to be
awaited on that same loop. A sync DRF view (or `asyncio.run(...)` inside one)
would run on a different loop/thread, and the reply would never wake it up,
so every action would time out. DRF is still used for what it is good at
(session auth + CSRF, permission classes, body parsing) via `_ActionGate`,
executed in a worker thread.
"""

from __future__ import annotations

import asyncio
import logging
import re

from asgiref.sync import sync_to_async
from django.core.exceptions import ValidationError
from django.http import JsonResponse
from django.views import View
from rest_framework import exceptions
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView

from servers.agent_registry import send_command
from servers.models import Server

from .permissions import IsAdmin, StepUpVerified

logger = logging.getLogger(__name__)

try:
    from audit.services import log_action
except ImportError:  # audit.services not built yet

    def log_action(actor, action, server=None, site=None, result="success", detail=""):
        """Stand-in for `audit.services.log_action` until the `audit` app ships it."""
        logger.info(
            "audit.services.log_action unavailable; action=%s actor=%s server=%s result=%s detail=%s",
            action,
            getattr(actor, "pk", actor),
            getattr(server, "pk", server),
            result,
            detail,
        )


RESULT_SUCCESS = "success"
RESULT_FAILURE = "failure"

# Container / compose project / image tag names. Deliberately strict: these
# values end up in docker/compose invocations on the managed host, so nothing
# that could be read as a flag, a path or shell syntax gets through.
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def _name_error(data, field: str) -> str | None:
    """Why `data[field]` is not a valid container/project/tag name, or None if it is.

    Returns the message instead of raising it: the text sent back to the client is
    always one of these fixed strings, never the text of an arbitrary exception.
    """
    value = data.get(field)
    if value is None or value == "":
        return f"{field} is required"
    if not isinstance(value, str) or not _NAME_RE.match(value):
        return (
            f"{field} must be 1-128 characters of letters, digits, '.', '_' or '-' "
            "and start with a letter or digit"
        )
    return None


class _Reject(Exception):
    """Raised by the sync preparation step to short-circuit with a response."""

    def __init__(self, body: dict, status: int):
        super().__init__(body.get("error") or body.get("detail") or "")
        self.response = JsonResponse(body, status=status)


def _error(message: str, code: str, status: int) -> JsonResponse:
    return JsonResponse({"ok": False, "error": message, "code": code}, status=status)


class _ActionGate(APIView):
    """Never routed. Borrowed for DRF's auth / permission / parsing pipeline."""

    permission_classes = [IsAuthenticated, IsAdmin, StepUpVerified]


class BaseActionView(View):
    """Shared plumbing for every allowlisted action endpoint.

    Subclasses set `command_type` (the agent message type from CONTRACTS.md),
    `action_name` (recorded in the audit log) and implement `build_payload`.
    Every field listed in `name_fields` is validated with `_NAME_RE` before
    `build_payload` runs.
    """

    http_method_names = ["post", "options"]

    command_type: str = ""
    action_name: str = ""
    timeout: float = 30
    name_fields: tuple[str, ...] = ()

    @classmethod
    def as_view(cls, **initkwargs):
        view = super().as_view(**initkwargs)
        # Same as DRF's APIView: CSRF is enforced by SessionAuthentication
        # inside `_ActionGate`, which yields a JSON 403 instead of an HTML one.
        view.csrf_exempt = True
        return view

    def build_payload(self, data) -> dict:
        raise NotImplementedError

    def describe(self, payload: dict) -> str:
        return ", ".join(f"{key}={value}" for key, value in payload.items())

    # -- sync half: auth, permissions, validation, DB lookup -----------------

    def _prepare(self, request):
        gate = _ActionGate()
        gate.args, gate.kwargs, gate.headers = (), {}, {}
        drf_request = gate.initialize_request(request)
        gate.request = drf_request
        try:
            gate.initial(drf_request)
            data = drf_request.data
        except (exceptions.NotAuthenticated, exceptions.AuthenticationFailed) as exc:
            # Session auth has no WWW-Authenticate challenge, so DRF itself
            # reports these as 403 as well.
            raise _Reject({"detail": str(exc.detail), "code": exc.detail.code}, 403)
        except exceptions.APIException as exc:
            detail = exc.detail
            code = getattr(detail, "code", None) or exc.default_code
            raise _Reject({"detail": str(detail), "code": code}, exc.status_code)

        if not hasattr(data, "get"):
            raise _Reject({"ok": False, "error": "request body must be a JSON object", "code": "invalid"}, 400)

        server_id = data.get("server_id")
        if not server_id:
            raise _Reject({"ok": False, "error": "server_id is required", "code": "invalid"}, 400)
        try:
            # Another workspace's server is "not found", exactly like an unknown id,
            # and no command is ever sent to its agent.
            server = Server.objects.for_user(drf_request.user).get(pk=server_id)
        except (Server.DoesNotExist, ValueError, TypeError, ValidationError):
            raise _Reject({"ok": False, "error": "server not found", "code": "server_not_found"}, 404)

        for field in self.name_fields:
            message = _name_error(data, field)
            if message:
                raise _Reject({"ok": False, "error": message, "code": "invalid"}, 400)
        payload = self.build_payload(data)

        return drf_request.user, server, payload

    def _audit(self, actor, server, result: str, detail: str) -> None:
        try:
            log_action(actor=actor, action=self.action_name, server=server, result=result, detail=detail)
        except Exception:  # the action already ran; never turn that into a 500
            logger.exception("audit log_action failed for action=%s server=%s", self.action_name, server.pk)

    # -- async half: runs on the ASGI loop, same loop as the agent consumer --

    async def post(self, request):
        try:
            actor, server, payload = await sync_to_async(self._prepare)(request)
        except _Reject as reject:
            return reject.response

        audit = sync_to_async(self._audit)
        target = self.describe(payload)

        def detail(message: str) -> str:
            return f"{target}: {message}" if target and message else (target or message)

        try:
            result = await send_command(
                server_id=str(server.id),
                command_type=self.command_type,
                payload=payload,
                timeout=self.timeout,
            )
        except ConnectionError:
            await audit(actor, server, RESULT_FAILURE, detail("agent offline"))
            return _error("agent is offline", "agent_offline", 503)
        except asyncio.TimeoutError:
            await audit(actor, server, RESULT_FAILURE, detail("agent did not reply in time"))
            return _error("agent did not reply in time", "agent_timeout", 504)
        except Exception:
            logger.exception("send_command failed for action=%s server=%s", self.action_name, server.pk)
            await audit(actor, server, RESULT_FAILURE, detail("failed to send command to agent"))
            return _error("failed to send command to agent", "agent_error", 502)

        if not isinstance(result, dict):
            result = {"ok": False, "output": "", "error": "malformed reply from agent"}

        ok = bool(result.get("ok"))
        await audit(
            actor,
            server,
            RESULT_SUCCESS if ok else RESULT_FAILURE,
            detail("" if ok else str(result.get("error") or "agent reported failure")),
        )
        return JsonResponse(result, status=200)


class RestartContainerView(BaseActionView):
    command_type = "restart_container"
    action_name = "restart_container"

    name_fields = ("container",)

    def build_payload(self, data) -> dict:
        return {"container": data["container"]}


class DeployView(BaseActionView):
    command_type = "compose_pull_up"
    action_name = "deploy"
    timeout = 120  # image pulls are slow

    name_fields = ("compose_project",)

    def build_payload(self, data) -> dict:
        return {"compose_project": data["compose_project"]}


class NginxReloadView(BaseActionView):
    command_type = "nginx_reload"
    action_name = "nginx_reload"

    def build_payload(self, data) -> dict:
        return {}


class RollbackView(BaseActionView):
    command_type = "rollback"
    action_name = "rollback"
    timeout = 120

    name_fields = ("compose_project", "target_tag")

    def build_payload(self, data) -> dict:
        return {"compose_project": data["compose_project"], "target_tag": data["target_tag"]}
