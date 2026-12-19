"""
Shared contract for talking to connected agents.

The `servers` app build implements the actual WebSocket consumer (servers/consumers.py)
that authenticates an agent and registers/unregisters it here. Every other app
(actions, terminal, logstream, alerts) sends commands to an agent through the
`send_command` helper below instead of touching the WebSocket layer directly.

Message envelope (both directions), see CONTRACTS.md for the full schema:
    {"type": "<message_type>", "request_id": "<uuid, optional>", "payload": {...}}
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from typing import Protocol


class AgentConnection(Protocol):
    server_id: str

    async def send_json(self, payload: dict) -> None:
        ...


_connections: dict[str, AgentConnection] = {}
# request_id -> (server_id the command went to, future). A reply only counts when it
# comes from that same server's agent: agents are run by (untrusted) tenants.
_pending: dict[str, tuple[str, asyncio.Future]] = {}


def terminal_group(server_id, session_id) -> str:
    """Channel-layer group for one terminal session's output, bound to its server.

    Both ``servers.AgentConsumer`` (sender) and ``terminal.TerminalConsumer`` (listener)
    use this, so an agent can only ever feed terminal sessions on its own server, never
    another workspace's, even if it learned or guessed a foreign session id.
    """
    digest = hashlib.sha256(f"{server_id}:{session_id}".encode()).hexdigest()[:40]
    return f"terminal_{digest}"


def register(server_id: str, connection: AgentConnection) -> None:
    _connections[server_id] = connection


def unregister(server_id: str) -> None:
    _connections.pop(server_id, None)


def is_online(server_id: str) -> bool:
    return server_id in _connections


def get_connection(server_id: str) -> AgentConnection | None:
    return _connections.get(server_id)


def resolve_command_result(server_id: str, request_id: str, result: dict) -> None:
    """Called by the servers WS consumer when an agent sends back a command_result.

    Ignored unless ``server_id`` is the server the command was sent to.
    """
    entry = _pending.get(request_id)
    if entry is None or entry[0] != str(server_id):
        return
    _pending.pop(request_id, None)
    future = entry[1]
    if not future.done():
        future.set_result(result)


async def send_command(server_id: str, command_type: str, payload: dict | None = None, timeout: float = 30) -> dict:
    """Send a command to a connected agent and await its result.

    Raises ConnectionError if the agent isn't connected, asyncio.TimeoutError if it
    doesn't reply in time.
    """
    connection = get_connection(server_id)
    if connection is None:
        raise ConnectionError(f"agent for server {server_id} is not connected")

    request_id = str(uuid.uuid4())
    future: asyncio.Future = asyncio.get_event_loop().create_future()
    _pending[request_id] = (str(server_id), future)

    await connection.send_json({"type": command_type, "request_id": request_id, "payload": payload or {}})

    try:
        return await asyncio.wait_for(future, timeout=timeout)
    finally:
        _pending.pop(request_id, None)
