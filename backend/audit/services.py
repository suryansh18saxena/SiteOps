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


def log_action(actor, action, server=None, site=None, result="success", detail=""):
    """Record one audit log row and return it.

    actor   -- the User who did it, or None for system events (an anonymous /
               unauthenticated user is stored as None too).
    action  -- short action type, e.g. "login", "restart_container".
    server  -- the target ``servers.Server`` (or its id), or None.
    site    -- the target ``sitesapp.Site`` (or its id), or None. If ``server``
               is omitted, the site's own server is recorded.
    result  -- "success" / "failure" (free-form short string).
    detail  -- optional free text.
    """
    if actor is not None and not getattr(actor, "is_authenticated", False):
        actor = None
    if actor is not None and actor.pk is None:
        actor = None

    server_id = _server_id(server)
    if server_id is None and site is not None:
        # A Site always belongs to a Server; keep the entry filterable by server.
        server_id = _server_id(getattr(site, "server_id", None))

    return AuditLogEntry.objects.create(
        actor=actor,
        actor_username=actor.get_username() if actor is not None else "",
        action=str(action),
        server_id=server_id,
        site_id=_site_id(site),
        result=str(result),
        detail="" if detail is None else str(detail),
    )


alog_action = sync_to_async(log_action, thread_sensitive=True)
