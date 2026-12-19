from __future__ import annotations

import logging
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.http import Http404, HttpResponse
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

import uuid

from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db import IntegrityError, transaction

from accounts.permissions import FreshAuthRequired, IsAdmin, IsAdminOrReadOnly
from accounts.tenancy import scoped_or_404

from .metrics import SERVER_METRICS, Window, metrics_response, parse_query
from .models import Server, ServerMetricSample
from .serializers import AddServerSerializer, ServerSerializer
from .tokens import generate_token, hash_token

logger = logging.getLogger(__name__)

ENROLLMENT_TOKEN_TTL = timedelta(hours=24)


def _log_action(actor, action, **kwargs) -> None:
    """Call audit.services.log_action (owned by the audit app, built in parallel).

    Imported lazily so this module still loads if the audit build hasn't landed yet;
    an audit failure must not turn a successful enrollment into a 500 after the
    one-time token has already been generated.
    """
    try:
        from audit.services import log_action
    except ImportError:
        logger.warning("audit.services.log_action unavailable; %s not audited", action)
        return
    try:
        log_action(actor, action, **kwargs)
    except Exception:
        logger.exception("audit log_action failed for %s", action)


def _public_base_url(request) -> str:
    base = getattr(settings, "SITEOPS_PUBLIC_URL", "") or request.build_absolute_uri("/")
    return base.rstrip("/")


def build_install_command(base_url: str, token: str, server_id) -> str:
    # install.sh takes <control-plane-url> <enrollment-token>; it converts http(s) to
    # ws(s) itself and downloads main.py / requirements.txt from SITEOPS_AGENT_SOURCE_URL.
    # `$(command -v sudo)` is empty on servers without sudo, where people log in as root.
    return (
        f"curl -fsSL {base_url}/install.sh | "
        f"$(command -v sudo) env SITEOPS_AGENT_SOURCE_URL={base_url}/agent "
        f"bash -s -- {base_url}/ws/agent/{server_id}/ {token}"
    )


AGENT_FILES = {
    "install.sh": "text/x-shellscript",
    "main.py": "text/x-python",
    "requirements.txt": "text/plain",
}


def agent_file(request, name: str):
    """Serve the agent installer/sources. Public on purpose: they hold no secrets and a
    new server has no credentials yet when it downloads them."""
    # The path is built from the allowlist's own key, so nothing from the URL ever
    # reaches the filesystem (no "../" tricks, whatever the URL pattern allows).
    for filename, content_type in AGENT_FILES.items():
        if filename == name:
            break
    else:
        raise Http404
    path = Path(settings.AGENT_SOURCE_DIR) / filename
    if not path.is_file():
        raise Http404
    return HttpResponse(path.read_bytes(), content_type=content_type)


class ServerListCreateView(APIView):
    """GET: the workspace's servers (any member). POST: add one to it (admins only)."""

    permission_classes = [IsAdminOrReadOnly]

    def get(self, request):
        servers = Server.objects.for_user(request.user).order_by("name")
        return Response(ServerSerializer(servers, many=True).data)

    def post(self, request):
        workspace_id = request.user.workspace_id
        if workspace_id is None:  # a superuser outside every workspace
            return Response({"detail": "You don't belong to a workspace."}, status=status.HTTP_400_BAD_REQUEST)
        serializer = AddServerSerializer(data=request.data, context={"workspace_id": workspace_id})
        serializer.is_valid(raise_exception=True)

        token = generate_token()
        try:
            with transaction.atomic():
                server = serializer.save(
                    workspace_id=workspace_id,
                    created_by=request.user,
                    status=Server.Status.PENDING,
                    enrollment_token_hash=hash_token(token),
                    enrollment_expires_at=timezone.now() + ENROLLMENT_TOKEN_TTL,
                )
        except IntegrityError:  # same name added concurrently
            raise ValidationError({"name": ["server with this name already exists."]})
        _log_action(request.user, "server_add", server=server, detail=f"Added server {server.name}")

        base_url = _public_base_url(request)
        return Response(
            {
                "server": ServerSerializer(server).data,
                # Shown exactly once — only the hash is stored.
                "enrollment_token": token,
                "install_command": build_install_command(base_url, token, server.id),
                "agent_ws_path": f"/ws/agent/{server.id}/",
            },
            status=status.HTTP_201_CREATED,
        )


class ServerMetricsView(APIView):
    """GET /api/servers/metrics/?metric=<m>&range=<r>[&server=<uuid>]...

    Downsampled history of one metric for the given servers (all of the workspace's
    servers if no `server` param; other workspaces' ids are simply absent). See
    CONTRACTS.md "Metrics history & dashboards".
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        metric, range_key = parse_query(request, SERVER_METRICS)
        ids = []
        for raw in request.query_params.getlist("server"):
            try:
                ids.append(uuid.UUID(raw))
            except (ValueError, AttributeError):
                raise ValidationError({"server": f"Invalid server id: {raw!r}."})

        servers = Server.objects.for_user(request.user).order_by("name")
        if ids:
            servers = servers.filter(pk__in=ids)
        owners = list(servers.values_list("id", "name"))

        window = Window(range_key)
        rows = (
            ServerMetricSample.objects.filter(
                server_id__in=[owner_id for owner_id, _ in owners],
                **window.sample_filter(),
            )
            .exclude(**{f"{metric}__isnull": True})
            .order_by("ts")
            .values_list("server_id", "ts", metric)
        )
        return Response(metrics_response(metric, window, owners, rows.iterator() if owners else []))


# ---------------------------------------------------------------- disconnect / remove


def kick_agent(server_id) -> None:
    """Close the agent's live WebSocket, wherever it is connected (see AgentConsumer.agent_kick)."""
    layer = get_channel_layer()
    if layer is None:
        return
    try:
        async_to_sync(layer.group_send)(f"agent-{server_id}", {"type": "agent.kick"})
    except Exception:
        logger.exception("could not notify agent %s to disconnect", server_id)


def revoke_credentials(server: Server) -> None:
    """Invalidate every token this server's agent could present."""
    Server.objects.filter(pk=server.pk).update(
        auth_token_hash="",
        enrollment_token_hash="",
        enrollment_expires_at=None,
        status=Server.Status.OFFLINE,
    )


class ServerDetailView(APIView):
    """GET: one server. DELETE: remove it (admin + fresh re-auth).

    Removing a server revokes its agent's credentials, closes the live connection and
    deletes the server with its sites, metric history and alerts. The audit log and
    terminal session recordings are kept.
    """

    def get_permissions(self):
        if self.request.method == "DELETE":
            return [IsAdmin(), FreshAuthRequired()]
        return [IsAuthenticated()]

    def get(self, request, server_id):
        return Response(ServerSerializer(scoped_or_404(Server, request.user, pk=server_id)).data)

    def delete(self, request, server_id):
        server = scoped_or_404(Server, request.user, pk=server_id)
        server_pk = server.pk  # the stored key: server.delete() clears server.pk
        name = server.name
        sites = server.sites.count()
        with transaction.atomic():
            revoke_credentials(server)
            _log_action(
                request.user,
                "server_remove",
                server=server,
                detail=f"Removed server {name} ({sites} site{'s' if sites != 1 else ''})",
            )
            server.delete()
        kick_agent(server_pk)
        return Response(status=status.HTTP_204_NO_CONTENT)


class ServerDisconnectView(APIView):
    """POST: revoke the agent's credentials and drop its connection; history is kept."""

    permission_classes = [IsAdmin, FreshAuthRequired]

    def post(self, request, server_id):
        server = scoped_or_404(Server, request.user, pk=server_id)
        revoke_credentials(server)
        kick_agent(server.id)
        _log_action(request.user, "server_disconnect", server=server, detail=f"Disconnected server {server.name}")
        server.refresh_from_db()
        return Response(ServerSerializer(server).data)


class ServerEnrollView(APIView):
    """POST: issue a fresh one-time install command (re-install or reconnect an agent).

    The old credentials stop working immediately, so a still-running agent is dropped.
    """

    permission_classes = [IsAdmin, FreshAuthRequired]

    def post(self, request, server_id):
        server = scoped_or_404(Server, request.user, pk=server_id)
        token = generate_token()
        Server.objects.filter(pk=server.pk).update(
            auth_token_hash="",
            enrollment_token_hash=hash_token(token),
            enrollment_expires_at=timezone.now() + ENROLLMENT_TOKEN_TTL,
            status=Server.Status.PENDING,
        )
        kick_agent(server.id)
        _log_action(request.user, "server_reenroll", server=server, detail=f"New install command for {server.name}")
        server.refresh_from_db()
        base_url = _public_base_url(request)
        return Response(
            {
                "server": ServerSerializer(server).data,
                "enrollment_token": token,
                "install_command": build_install_command(base_url, token, server.id),
                "agent_ws_path": f"/ws/agent/{server.id}/",
            }
        )
