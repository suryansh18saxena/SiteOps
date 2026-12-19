"""Audit logging helper — the single entry point every other app calls.

    from audit.services import log_action

    log_action(request.user, "restart_container", server=server, site=site)
    log_action(None, "agent_disconnected", server=server, result="failure", detail="timeout")

The signature is a cross-app contract (see CONTRACTS.md) — don't change it.

``log_action`` is synchronous (it does one ORM insert). From async code (e.g. a
Channels consumer) use ``await alog_action(...)``, which takes the same arguments.
"""
from __future__ import annotations

import uuid

from asgiref.sync import sync_to_async

from .models import AuditLogEntry


def _server_id(server):
    """Accept a Server instance, a UUID, a UUID string, or None."""
    if server is None:
        return None
    value = getattr(server, "pk", server)
    if value is None or isinstance(value, uuid.UUID):
        return value
    return uuid.UUID(str(value))


def _site_id(site):
    """Accept a Site instance, an int (or int-like string), or None."""
    if site is None:
        return None
    value = getattr(site, "pk", site)
    return None if value is None else int(value)


def _workspace_id(actor, server, server_id, site):
    """Whose audit log the entry goes into: the actor's workspace, else the target's."""
    workspace_id = getattr(actor, "workspace_id", None) if actor is not None else None
    if workspace_id is not None:
        return workspace_id
    workspace_id = getattr(server, "workspace_id", None)
    if workspace_id is None and site is not None and getattr(site, "server_id", None) is not None:
        workspace_id = getattr(getattr(site, "server", None), "workspace_id", None)
    if workspace_id is None and server_id is not None:
        from servers.models import Server

        workspace_id = Server.objects.filter(pk=server_id).values_list("workspace_id", flat=True).first()
    return workspace_id


def log_action(actor, action, server=None, site=None, result="success", detail="", workspace=None):
    """Record one audit log row and return it.

    actor   -- the User who did it, or None for system events (an anonymous /
               unauthenticated user is stored as None too).
    action  -- short action type, e.g. "login", "restart_container".
    server  -- the target ``servers.Server`` (or its id), or None.
    site    -- the target ``sitesapp.Site`` (or its id), or None. If ``server``
               is omitted, the site's own server is recorded.
    result  -- "success" / "failure" (free-form short string).
    detail  -- optional free text.
    workspace -- optional ``accounts.Workspace`` (or id) for an event with no actor
               that still concerns a known workspace (a failed login for an existing
               username).

    The entry belongs to ``workspace`` if given, else to the actor's workspace, else
    (system events) to the server's/site's workspace, else to none (e.g. a failed
    login for an unknown username): then it is listed in no workspace's audit log.
    """
    if actor is not None and not getattr(actor, "is_authenticated", False):
        actor = None
    if actor is not None and actor.pk is None:
        actor = None

    server_id = _server_id(server)
    if server_id is None and site is not None:
        # A Site always belongs to a Server; keep the entry filterable by server.
        server_id = _server_id(getattr(site, "server_id", None))

    if workspace is not None:
        workspace_id = getattr(workspace, "pk", workspace)
    else:
        workspace_id = _workspace_id(actor, server, server_id, site)

    return AuditLogEntry.objects.create(
        workspace_id=workspace_id,
        actor=actor,
        actor_username=actor.get_username() if actor is not None else "",
        action=str(action),
        server_id=server_id,
        site_id=_site_id(site),
        result=str(result),
        detail="" if detail is None else str(detail),
    )


alog_action = sync_to_async(log_action, thread_sensitive=True)
