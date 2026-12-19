"""Browser-facing consumer for the emergency raw terminal.

Browser -> server frames (JSON):
    {"type": "input", "data": "<keystrokes>"}

Server -> browser frames (JSON):
    {"type": "ready", "session_id": "..."}      PTY is open, start typing
    {"type": "output", "data": "<raw PTY output>"}
    {"type": "exit", "exit_code": <int|null>}   the shell exited; followed by a close
    {"type": "error", "detail": "..."}          followed by a close

Optional query string ``?cols=<n>&rows=<n>`` sets the initial PTY size.

A connection that is not authenticated + admin + freshly re-authenticated is
rejected during the handshake (never accepted). Close codes after accept:
4404 unknown server (also: a server of another workspace, indistinguishable from
an id that doesn't exist; no command reaches its agent), 4502 agent unreachable /
refused, 4500 internal failure.

Nothing is executed on the control plane: the agent owns the PTY, and every
byte goes through ``servers.agent_registry.send_command``.
"""
from __future__ import annotations

import asyncio
import logging
import re
import uuid
from urllib.parse import parse_qs

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.utils import timezone

from accounts.permissions import has_fresh_auth, origin_allowed
from audit import services as audit_services
from servers import agent_registry
from servers.models import Server

from .models import TerminalSession

logger = logging.getLogger(__name__)

_SESSION_ID_SAFE = re.compile(r"^[A-Za-z0-9._-]{1,80}$")
OPEN_TIMEOUT = 15
INPUT_TIMEOUT = 15
CLOSE_TIMEOUT = 5
MAX_INPUT_CHARS = 64 * 1024
# Every byte shown is stored in the session recording; cap it so one runaway command
# (`cat` of a huge file, `yes`) can't fill the database. The session ends at the cap.
MAX_RECORDING_CHARS = 5 * 1024 * 1024


_origin_allowed = origin_allowed


class TerminalConsumer(AsyncJsonWebsocketConsumer):
    session: TerminalSession | None = None
    group_name: str | None = None

    # ------------------------------------------------------------- connect

    async def connect(self):
        self.server_id = str(self.scope["url_route"]["kwargs"]["server_id"])
        self.user = self.scope.get("user")

        denied = await self._deny_reason()
        if denied:
            if self.user is not None and getattr(self.user, "is_authenticated", False):
                await self._audit("terminal_open", result="failure", detail=f"denied: {denied}")
            await self.close(code=4403)
            return

        await self.accept()

        # Only a server in the user's own workspace; another workspace's is "unknown".
        self.server = await self._get_server()
        if self.server is None:
            await self._fail("Unknown server.", 4404)
            return

        # Join the group for the id we propose *before* asking the agent to
        # open the PTY, so the first bytes of output can't be missed.
        proposed = uuid.uuid4().hex
        await self._join(proposed)
        try:
            result = await agent_registry.send_command(
                self.server_id,
                "open_terminal",
                {"session_id": proposed, **self._pty_size()},
                timeout=OPEN_TIMEOUT,
            )
        except ConnectionError:
            await self._open_failed("agent is not connected", "The server's agent is not connected.")
            return
        except asyncio.TimeoutError:
            # The agent may have opened the PTY anyway; make sure it's torn down.
            await self._send_close(proposed)
            await self._open_failed("agent timed out", "The server's agent did not respond.")
            return

        result = result if isinstance(result, dict) else {}
        if result.get("ok") is False:
            error = str(result.get("error") or "agent refused to open a terminal")
            await self._open_failed(error, error)
            return

        session_id = self._extract_session_id(result) or proposed
        if session_id != proposed:
            await self._leave()
            await self._join(session_id)

        try:
            self.session = await self._create_session(session_id)
            # Fail closed: no audit entry, no terminal.
            await self._audit("terminal_open", detail=f"session {session_id}", strict=True)
        except Exception:
            logger.exception("could not record terminal session %s", session_id)
            if self.session is None:
                await self._send_close(session_id)
            await self._fail("Could not record the session; terminal refused.", 4500)
            return

        await self.send_json({"type": "ready", "session_id": session_id})

    async def _deny_reason(self) -> str | None:
        user = self.user
        if user is None or not getattr(user, "is_authenticated", False):
            return "not authenticated"
        if getattr(user, "role", None) != "admin":
            return "admin role required"
        if not _origin_allowed(self.scope):
            return "untrusted origin"
        session = self.scope.get("session")
        if session is None or not await database_sync_to_async(has_fresh_auth)(session):
            return "step-up re-authentication required"
        return None

    def _pty_size(self) -> dict:
        query = parse_qs((self.scope.get("query_string") or b"").decode("latin1"))
        size = {}
        for key, upper in (("cols", 500), ("rows", 300)):
            try:
                size[key] = max(2, min(upper, int(query[key][0])))
            except (KeyError, IndexError, ValueError):
                pass
        return size

    @staticmethod
    def _extract_session_id(result: dict) -> str | None:
        candidates = [result.get("session_id")]
        output = result.get("output")
        if isinstance(output, dict):
            candidates.append(output.get("session_id"))
        for candidate in candidates:
            if isinstance(candidate, str) and _SESSION_ID_SAFE.match(candidate):
                return candidate
        return None

    # ------------------------------------------------------------- browser -> agent

    async def receive_json(self, content, **kwargs):
        if self.session is None or not isinstance(content, dict):
            return
        if content.get("type") != "input":
            return
        data = content.get("data")
        if not isinstance(data, str) or not data:
            return
        if len(data) > MAX_INPUT_CHARS:
            await self.send_json({"type": "error", "detail": "Input too large; dropped."})
            return
        try:
            await agent_registry.send_command(
                self.server_id,
                "terminal_input",
                {"session_id": self.session.session_id, "data": data},
                timeout=INPUT_TIMEOUT,
            )
        except ConnectionError:
            await self._fail("The server's agent disconnected.", 4502)
        except asyncio.TimeoutError:
            await self._fail("The server's agent stopped responding.", 4502)

    # ------------------------------------------------------------- agent -> browser

    async def terminal_data(self, event):
        """Channel-layer handler for ``terminal.data`` (see CONTRACTS.md fan-out)."""
        if self.session is None:
            return
        data = event.get("data")
        if isinstance(data, str) and data:
            self._recorded_chars = getattr(self, "_recorded_chars", 0) + len(data)
            if self._recorded_chars > MAX_RECORDING_CHARS:
                await self._fail("Session recording limit reached; terminal closed.", 4413)
                return
            # Record first: nothing reaches the screen that isn't in the transcript.
            await database_sync_to_async(self.session.append_output)(data)
            await self.send_json({"type": "output", "data": data})
        if event.get("closed"):
            # The agent reports the shell exited; end the session.
            await self.send_json({"type": "exit", "exit_code": event.get("exit_code")})
            await self.close(code=1000)

    # ------------------------------------------------------------- disconnect

    async def disconnect(self, code):
        await self._leave()
        session, self.session = self.session, None
        if session is None:
            return
        await self._send_close(session.session_id)
        try:
            await self._mark_closed(session)
        except Exception:
            logger.exception("could not mark terminal session %s closed", session.session_id)
        await self._audit("terminal_close", detail=f"session {session.session_id}")

    # ------------------------------------------------------------- helpers

    async def decode_json(self, text_data):  # tolerate garbage frames
        try:
            return await super().decode_json(text_data)
        except ValueError:
            return None

    async def _join(self, session_id: str):
        # Bound to this server (see servers.agent_registry.terminal_group).
        self.group_name = agent_registry.terminal_group(self.server_id, session_id)
        await self.channel_layer.group_add(self.group_name, self.channel_name)

    async def _leave(self):
        if self.group_name:
            await self.channel_layer.group_discard(self.group_name, self.channel_name)
            self.group_name = None

    async def _fail(self, detail: str, code: int):
        await self.send_json({"type": "error", "detail": detail})
        await self.close(code=code)

    async def _open_failed(self, audit_detail: str, user_detail: str):
        await self._audit("terminal_open", result="failure", detail=audit_detail)
        await self._fail(user_detail, 4502)

    async def _send_close(self, session_id: str):
        try:
            await agent_registry.send_command(
                self.server_id, "close_terminal", {"session_id": session_id}, timeout=CLOSE_TIMEOUT
            )
        except (ConnectionError, asyncio.TimeoutError):
            logger.warning("could not send close_terminal for session %s", session_id)
        except Exception:
            logger.exception("close_terminal failed for session %s", session_id)

    async def _audit(self, action: str, result: str = "success", detail: str = "", strict=False):
        try:
            await database_sync_to_async(self._log_action)(action, result, detail)
        except Exception:
            if strict:
                raise
            logger.exception("audit log_action(%s) failed", action)

    def _log_action(self, action, result, detail):
        # Looked up at call time so tests can patch audit.services.log_action.
        audit_services.log_action(
            self.user, action, server=self.server_id, result=result, detail=detail
        )

    @database_sync_to_async
    def _get_server(self) -> Server | None:
        return Server.objects.for_user(self.user).filter(pk=self.server_id).first()

    @database_sync_to_async
    def _create_session(self, session_id: str) -> TerminalSession:
        return TerminalSession.objects.create(
            server=self.server,
            server_name=self.server.name,
            workspace_id=self.server.workspace_id,
            opened_by=self.user,
            session_id=session_id,
        )

    @database_sync_to_async
    def _mark_closed(self, session: TerminalSession):
        TerminalSession.objects.filter(pk=session.pk, closed_at__isnull=True).update(
            closed_at=timezone.now()
        )
