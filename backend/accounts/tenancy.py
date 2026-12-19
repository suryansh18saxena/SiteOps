"""Workspace (tenant) scoping, shared by every app.

Every user belongs to exactly one ``accounts.Workspace``; everything a user can see
or touch (servers and, through them, sites, metric samples, agent connections; alerts,
audit entries, terminal sessions, other users) belongs to one too. **Never** look up a
tenant-owned row with a bare ``Model.objects...`` in a request/consumer path: go
through ``for_user`` so another workspace's row simply does not exist (404, absent
from lists), the same as an id that was never issued.

    Server.objects.for_user(request.user).get(pk=server_id)
    get_object_or_404(Site.objects.for_user(request.user), pk=site_id)
    scoped_or_404(Server, request.user, pk=server_id)

A user without a workspace (only possible for a Django superuser or a legacy row)
gets an empty queryset from every ``for_user``.

Celery tasks that run across all servers must keep workspaces apart themselves:
derive an object's workspace from its server (``server.workspace_id``) and never
mix rows from different workspaces in one notification or de-duplication key.
"""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import models
from django.http import Http404


def workspace_id_of(user) -> int | None:
    """The id of the workspace ``user`` belongs to, or None (anonymous / no workspace)."""
    if user is None or not getattr(user, "is_authenticated", False):
        return None
    return getattr(user, "workspace_id", None)


class WorkspaceScopedQuerySet(models.QuerySet):
    """QuerySet whose rows belong to a workspace via ``workspace_field`` (a lookup path)."""

    #: Lookup path from the model to its ``accounts.Workspace``, e.g. ``"server__workspace"``.
    workspace_field = "workspace"

    def for_workspace(self, workspace_id):
        if workspace_id is None:
            return self.none()
        return self.filter(**{self.workspace_field: workspace_id})

    def for_user(self, user):
        """Only the rows in ``user``'s workspace (none for a user without one)."""
        return self.for_workspace(workspace_id_of(user))


def scoped_or_404(model_or_queryset, user, **lookup):
    """``get_object_or_404`` restricted to ``user``'s workspace.

    Takes a model or one of its (workspace-scoped) querysets. Malformed ids (e.g. a
    non-UUID string) are a 404 too, so ids can't be probed.
    """
    if isinstance(model_or_queryset, models.QuerySet):
        queryset = model_or_queryset
    else:
        queryset = model_or_queryset.objects.all()
    try:
        return queryset.for_user(user).get(**lookup)
    except (queryset.model.DoesNotExist, ValueError, TypeError, ValidationError):
        raise Http404
