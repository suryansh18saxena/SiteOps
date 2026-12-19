"""
Browser-facing live log tail/search consumer.

Flow (see CONTRACTS.md "Fan-out from the agent connection to browser consumers"):
- On connect, joins the channel group ``logs_<server_id>`` so it receives the
  ``log.chunk`` fan-out that ``servers.AgentConsumer`` sends whenever the agent
  pushes a ``log_chunk`` message for that server (no direct coupling to the
  agent connection).
- Also asks the agent directly for an initial batch of lines via
  ``servers.agent_registry.send_command(..., "get_logs", ...)`` -- the same
  helper every other feature uses to talk to a connected agent.
- Lets the browser ask for more history / a different search term by sending
  a small JSON control message, which re-issues ``get_logs``.

Message envelope sent to the browser:
    {"type": "log_batch" | "log_chunk" | "error", ...}
"""

from __future__ import annotations

import asyncio
import json
import logging
import re

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer

from accounts.permissions import origin_allowed
from servers import agent_registry
from servers.models import Server

logger = logging.getLogger(__name__)

DEFAULT_LINES = 200
MAX_LINES = 5000
MAX_SEARCH_LEN = 200
# Same shape the actions API and the agent accept for a container name.
_CONTAINER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def _normalize_lines(value) -> list[str]:
    """The agent's ``command_result.output`` may be a list of lines or one
    newline-joined string; always hand the browser a list of strings."""
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return value.splitlines()
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value]
    return [str(value)]


class LogConsumer(AsyncWebsocketConsumer):
    """ws/logs/<uuid:server_id>/<container_name>/

    Tails and searches the logs of one container on one server of the user's own
    workspace. Any other server id (unknown, or another workspace's) is rejected with
    close code 4404 before the handshake completes: nothing is sent to its agent and
    the socket never joins its log group.
    """

    async def connect(self):
        user = self.scope.get("user")
        if user is None or not user.is_authenticated:
            await self.close(code=4401)
            return
        if not origin_allowed(self.scope):
            # Cross-site WebSocket hijacking: another site's page using this user's cookie.
            await self.close(code=4403)
            return

        self.server_id = str(self.scope["url_route"]["kwargs"]["server_id"])
        self.container = str(self.scope["url_route"]["kwargs"]["container_name"])
        if not _CONTAINER_RE.match(self.container):
            await self.close(code=4400)
            return
        if not await self._server_visible(user):
            await self.close(code=4404)
            return
        self.group_name = f"logs_{self.server_id}"

        await self.channel_layer.group_add(self.group_name, self.channel_name)
        await self.accept()

        self._start_fetch(lines=DEFAULT_LINES, search=None)

    async def disconnect(self, close_code):
        task = getattr(self, "_fetch_task", None)
        if task is not None and not task.done():
            task.cancel()
        group_name = getattr(self, "group_name", None)
        if group_name:
            await self.channel_layer.group_discard(group_name, self.channel_name)

    async def receive(self, text_data=None, bytes_data=None):
        """Client -> server control message, e.g.:
        {"action": "fetch", "lines": 500, "search": "error"}
        """
        if not text_data:
            return
        try:
            data = json.loads(text_data)
        except (TypeError, ValueError):
            await self._send_error("invalid JSON")
            return
        if not isinstance(data, dict):
            await self._send_error("message must be a JSON object")
            return

        action = data.get("action", "fetch")
        if action != "fetch":
            await self._send_error(f"unknown action: {action}")
            return

        lines = data.get("lines", DEFAULT_LINES)
        try:
            lines = int(lines)
        except (TypeError, ValueError):
            lines = DEFAULT_LINES
        lines = max(1, min(lines, MAX_LINES))

        search = data.get("search")
        search = search.strip()[:MAX_SEARCH_LEN] if isinstance(search, str) else None
        search = search or None

        self._start_fetch(lines=lines, search=search)

    def _start_fetch(self, *, lines: int, search: str | None):
        """Run get_logs in the background so the consumer keeps dispatching
        live ``log.chunk`` events (and newer fetch requests) while the agent
        is replying. A newer request supersedes any still in flight."""
        self._fetch_seq = getattr(self, "_fetch_seq", 0) + 1
        previous = getattr(self, "_fetch_task", None)
        if previous is not None and not previous.done():
            previous.cancel()
        self._fetch_task = asyncio.ensure_future(
            self._fetch_and_send(lines=lines, search=search, seq=self._fetch_seq)
        )

    async def _fetch_and_send(self, *, lines: int, search: str | None, seq: int):
        payload = {"container": self.container, "lines": lines}
        if search:
            payload["search"] = search

        try:
            result = await agent_registry.send_command(
                server_id=self.server_id,
                command_type="get_logs",
                payload=payload,
                timeout=30,
            )
        except ConnectionError:
            await self._send_error("agent is not connected")
            return
        except asyncio.TimeoutError:
            await self._send_error("agent did not respond in time")
            return
        except asyncio.CancelledError:
            raise
        except Exception:  # never let a background fetch die silently
            logger.exception("get_logs failed for server %s", self.server_id)
            await self._send_error("failed to fetch logs")
            return

        if seq != self._fetch_seq:
            return  # superseded by a newer request

        result = result if isinstance(result, dict) else {"output": result}
        if result.get("ok") is False:
            await self._send_error(str(result.get("error") or "agent failed to fetch logs"))
            return

        await self.send_json(
            {
                "type": "log_batch",
                "container": self.container,
                "lines": _normalize_lines(result.get("output") or result.get("lines")),
                "requested_lines": lines,
                "search": search,
            }
        )

    # --- fan-out from servers.AgentConsumer -------------------------------

    async def log_chunk(self, event: dict):
        """Handler for the ``log.chunk`` group_send type (dots become
        underscores per Channels' routing convention). ``event`` carries the
        agent's ``log_chunk`` payload: {"container": ..., "lines": [...]}.
        """
        if event.get("container") != self.container:
            # Group is shared by every container on this server; only forward
            # chunks for the container this socket cares about.
            return

        await self.send_json(
            {
                "type": "log_chunk",
                "container": event.get("container"),
                "lines": _normalize_lines(event.get("lines")),
            }
        )

    # --- helpers ------------------------------------------------------------

    @database_sync_to_async
    def _server_visible(self, user) -> bool:
        return Server.objects.for_user(user).filter(pk=self.server_id).exists()

    async def send_json(self, content: dict):
        await self.send(text_data=json.dumps(content))

    async def _send_error(self, message: str):
        await self.send_json({"type": "error", "message": message})
