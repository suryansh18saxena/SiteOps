from django.core.exceptions import ValidationError
from rest_framework import generics
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import FreshAuthRequired, IsAdmin
from accounts.tenancy import scoped_or_404
from servers.models import Server

from .models import TerminalSession
from .serializers import TerminalSessionDetailSerializer, TerminalSessionSerializer


class PreflightView(APIView):
    """Tells the terminal page whether the WebSocket would be accepted.

    A rejected WebSocket handshake carries no reason the browser can read, so
    the page asks here first: 403 with ``code: "reauth_required"`` means "show
    the step-up prompt, POST /api/accounts/reauth/, then retry".

    Optional ``?server=<uuid>``: 404 unless that server is in the caller's workspace
    (the WebSocket would refuse it as an unknown server).
    """

    permission_classes = [IsAdmin, FreshAuthRequired]

    def get(self, request):
        server = request.query_params.get("server")
        if server:
            scoped_or_404(Server, request.user, pk=server)
        return Response({"ok": True})


class SessionListView(generics.ListAPIView):
    """The workspace's recorded sessions, newest first. Optional ``?server=<uuid>`` filter."""

    permission_classes = [IsAdmin]
    serializer_class = TerminalSessionSerializer

    def get_queryset(self):
        qs = TerminalSession.objects.for_user(self.request.user).select_related("server", "opened_by")
        server = self.request.query_params.get("server")
        if server:
            try:
                qs = qs.filter(server_id=server)
            except (ValueError, TypeError, ValidationError):
                qs = qs.none()
        return qs


class SessionDetailView(generics.RetrieveAPIView):
    """One session of the caller's workspace including its recorded transcript (else 404)."""

    permission_classes = [IsAdmin]
    serializer_class = TerminalSessionDetailSerializer

    def get_queryset(self):
        return TerminalSession.objects.for_user(self.request.user).select_related("server", "opened_by")
