"""
AgentConsumer — the control-plane end of an agent's outbound WebSocket.

Envelope (both directions): {"type": ..., "request_id": ..., "payload": {...}}
See CONTRACTS.md. The first message must be `register`; anything else closes the socket.

Register payload: {"auth_token": "<token>", "hostname": "<host>"}.
  * Normal connect: auth_token is the long-lived token.
  * First-ever connect: the single-use enrollment token is sent instead (either in
    `auth_token` or in `enrollment_token`). It is exchanged for a fresh auth token,
    which is returned once in the reply and stored only as a hash.
Reply: {"type": "registered", "payload": {"server_id": ..., "auth_token"?: "<new token>"}}
"""

from __future__ import annotations

import asyncio
import json
import logging
import re

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.db import transaction
from django.utils import timezone

from sitesapp.services import handle_docker_event, record_container_metrics

from . import agent_registry
from .metrics import SERVER_METRICS, coerce_number, sanitize_host_metrics
from .models import Server, ServerMetricSample
from .tokens import generate_token, hash_token, token_matches

logger = logging.getLogger(__name__)

CLOSE_BAD_MESSAGE = 4400
CLOSE_UNAUTHORIZED = 4401
# Closed by an admin (server disconnected / removed / re-enrolled in SiteOps).
CLOSE_REVOKED = 4403

# Superseded by a newer connection from the same server's agent.
CLOSE_REPLACED = 4409

# An unauthenticated socket that hasn't registered within this long is dropped, so
# idle connections from the internet can't pile up on the public agent endpoint.
REGISTER_TIMEOUT = 15
# Largest text frame accepted from an agent (the agent caps its own at 1 MiB).
MAX_FRAME_CHARS = 2 * 1024 * 1024

# Channels group names: ASCII alphanumerics, hyphens, underscores, periods; < 100 chars.
_GROUP_SAFE = re.compile(r"^[A-Za-z0-9._-]{1,80}$")


class AgentConsumer(AsyncJsonWebsocketConsumer):
    async def connect(self):
        self.server_id = str(self.scope["url_route"]["kwargs"]["server_id"])
        self.registered = False
        self._register_deadline = None
        await self.accept()
        self._register_deadline = asyncio.get_running_loop().call_later(
            REGISTER_TIMEOUT, self._register_timed_out
        )

    def _register_timed_out(self):
        self._register_deadline = None
        if not self.registered:
            asyncio.ensure_future(self.close(code=CLOSE_UNAUTHORIZED))

    def _cancel_register_deadline(self):
        deadline = getattr(self, "_register_deadline", None)
        if deadline is not None:
            deadline.cancel()
            self._register_deadline = None

    async def disconnect(self, code):
        self._cancel_register_deadline()
        if not getattr(self, "registered", False):
            return
        self.registered = False
        if self.channel_layer is not None:
            await self.channel_layer.group_discard(f"agent-{self.server_id}", self.channel_name)
        # A reconnecting agent may already have replaced us in the registry; only
        # tear down state if this connection is still the current one.
        if agent_registry.get_connection(self.server_id) is self:
            agent_registry.unregister(self.server_id)
            await self._mark_offline()

    async def receive(self, text_data=None, bytes_data=None, **kwargs):
        if text_data and len(text_data) > MAX_FRAME_CHARS:
            await self.close(code=CLOSE_BAD_MESSAGE)
            return
        try:
            content = json.loads(text_data) if text_data else None
        except ValueError:
            content = None
        if not isinstance(content, dict):
            await self.close(code=CLOSE_BAD_MESSAGE)
            return
        await self.receive_json(content)

    async def receive_json(self, content, **kwargs):
        msg_type = content.get("type")
        payload = content.get("payload")
        if not isinstance(payload, dict):
            payload = {}

        if not self.registered:
            if msg_type != "register":
                await self.close(code=CLOSE_UNAUTHORIZED)
                return
            await self.handle_register(payload)
            return

        handler = self._handlers.get(msg_type)
        if handler is None:
            logger.warning("agent %s sent unknown message type %r", self.server_id, msg_type)
            return
        await handler(self, payload, content.get("request_id"))

    # -- register -----------------------------------------------------------------

    async def handle_register(self, payload: dict):
        hostname = payload.get("hostname")
        hostname = hostname[:255] if isinstance(hostname, str) else ""
        ok, new_auth_token = await self._authenticate(
            payload.get("auth_token"), payload.get("enrollment_token"), hostname
        )
        if not ok:
            await self.close(code=CLOSE_UNAUTHORIZED)
            return

        self._cancel_register_deadline()
        # A server has exactly one live agent connection. An older one is usually a
        # half-open socket left behind by a network drop: close it rather than let it
        # linger (and later mark the server offline when it finally times out).
        previous = agent_registry.get_connection(self.server_id)
        self.registered = True
        agent_registry.register(self.server_id, self)
        if previous is not None and previous is not self:
            try:
                await previous.close(code=CLOSE_REPLACED)
            except Exception:
                logger.debug("could not close superseded agent connection for %s", self.server_id)
        if self.channel_layer is not None:
            await self.channel_layer.group_add(f"agent-{self.server_id}", self.channel_name)

        reply = {"server_id": self.server_id}
        if new_auth_token:
            reply["auth_token"] = new_auth_token
        await self.send_json({"type": "registered", "payload": reply})

    @database_sync_to_async
    def _authenticate(self, auth_token, enrollment_token, hostname: str):
        """Validate credentials and mark the server online.

        Returns (ok, new_auth_token); new_auth_token is set only when an enrollment
        token was exchanged.
        """
        try:
            server = Server.objects.get(pk=self.server_id)
        except Server.DoesNotExist:
            return False, None

        now = timezone.now()
        update = {"status": Server.Status.ONLINE, "last_seen_at": now}
        if hostname:
            update["hostname"] = hostname

        if token_matches(auth_token, server.auth_token_hash):
            Server.objects.filter(pk=server.pk).update(**update)
            return True, None

        candidate = next(
            (t for t in (enrollment_token, auth_token) if token_matches(t, server.enrollment_token_hash)),
            None,
        )
        if candidate is None:
            return False, None
        if server.enrollment_expires_at and server.enrollment_expires_at < now:
            return False, None

        new_token = generate_token()
        # Conditional update makes the exchange single-use even if two connections race.
        consumed = Server.objects.filter(
            pk=server.pk, enrollment_token_hash=server.enrollment_token_hash
        ).update(
            enrollment_token_hash="",
            enrollment_expires_at=None,
            auth_token_hash=hash_token(new_token),
            **update,
        )
        if not consumed:
            return False, None
        return True, new_token

    async def agent_kick(self, event):
        """Group message from the servers views: credentials were revoked, drop the agent."""
        await self.close(code=CLOSE_REVOKED)

    @database_sync_to_async
    def _mark_offline(self):
        Server.objects.filter(pk=self.server_id).update(status=Server.Status.OFFLINE)

    # -- post-register message handlers -------------------------------------------

    async def handle_heartbeat(self, payload: dict, request_id=None):
        if not await self._save_heartbeat(payload):
            # Server removed or its credentials revoked since this agent registered.
            await self.close(code=CLOSE_REVOKED)

    @database_sync_to_async
    def _save_heartbeat(self, payload: dict):
        """Latest metrics on Server.last_metrics (minus `containers`), one history
        sample, then per-container metrics onto the matching Sites."""
        now = timezone.now()
        metrics = sanitize_host_metrics(payload)
        # A revoked server has an empty auth_token_hash; it must not flip back to online.
        updated = Server.objects.filter(pk=self.server_id).exclude(auth_token_hash="").update(
            last_seen_at=now, last_metrics=metrics, status=Server.Status.ONLINE
        )
        if not updated:
            return False
        ServerMetricSample.objects.create(
            server_id=self.server_id, ts=now, **{field: coerce_number(metrics.get(field)) for field in SERVER_METRICS}
        )

        containers = payload.get("containers")
        if not containers:
            return True
        try:
            with transaction.atomic():
                server = Server.objects.get(pk=self.server_id)
                record_container_metrics(server, containers, now)
        except Exception:
            # A malformed containers list must never break the heartbeat itself.
            logger.exception("record_container_metrics failed for server %s", self.server_id)
        return True

    async def handle_docker_event(self, payload: dict, request_id=None):
        try:
            await self._dispatch_docker_event(payload)
        except Exception:
            # A discovery bug must not drop the agent connection.
            logger.exception("handle_docker_event failed for server %s", self.server_id)

    @database_sync_to_async
    def _dispatch_docker_event(self, payload: dict):
        server = Server.objects.get(pk=self.server_id)
        handle_docker_event(server, payload.get("event"), payload)

    async def handle_command_result(self, payload: dict, request_id=None):
        if not request_id:
            logger.warning("agent %s sent command_result without request_id", self.server_id)
            return
        agent_registry.resolve_command_result(self.server_id, str(request_id), payload)

    async def handle_log_chunk(self, payload: dict, request_id=None):
        await self.channel_layer.group_send(
            f"logs_{self.server_id}", {**payload, "type": "log.chunk"}
        )

    async def handle_terminal_data(self, payload: dict, request_id=None):
        session_id = str(payload.get("session_id") or "")
        if not _GROUP_SAFE.match(session_id):
            logger.warning("agent %s sent terminal_data with invalid session_id", self.server_id)
            return
        # Bound to this server: an agent can't write into another server's terminal.
        await self.channel_layer.group_send(
            agent_registry.terminal_group(self.server_id, session_id), {**payload, "type": "terminal.data"}
        )

    _handlers = {
        "heartbeat": handle_heartbeat,
        "docker_event": handle_docker_event,
        "command_result": handle_command_result,
        "log_chunk": handle_log_chunk,
        "terminal_data": handle_terminal_data,
    }
