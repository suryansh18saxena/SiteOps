import uuid

from rest_framework.exceptions import ValidationError
from rest_framework.generics import ListAPIView
from rest_framework.pagination import PageNumberPagination

from accounts.permissions import IsAdmin

from .models import AuditLogEntry
from .serializers import AuditLogEntrySerializer


class AuditPagination(PageNumberPagination):
    page_size = 50
    page_size_query_param = "page_size"
    max_page_size = 200


class AuditLogListView(ListAPIView):
    """GET /api/audit/ — admin-only, the caller's workspace only, newest first, paginated.

    Response: ``{"count", "next", "previous", "results": [entry, ...]}``.

    Query params (all optional, combined with AND):
      server  (alias server_id) — server UUID
      site    (alias site_id)   — site id
      user    (alias actor)     — user id, or exact username
      action                    — exact action type
      result                    — e.g. success / failure
      page, page_size (max 200)
    """

    permission_classes = [IsAdmin]
    serializer_class = AuditLogEntrySerializer
    pagination_class = AuditPagination

    def _param(self, *names):
        for name in names:
            value = self.request.query_params.get(name)
            if value:
                return value
        return None

    def get_queryset(self):
        qs = AuditLogEntry.objects.for_user(self.request.user)

        server = self._param("server", "server_id")
        if server:
            try:
                qs = qs.filter(server_id=uuid.UUID(server))
            except ValueError:
                raise ValidationError({"server": "Must be a valid UUID."})

        site = self._param("site", "site_id")
        if site:
            try:
                qs = qs.filter(site_id=int(site))
            except ValueError:
                raise ValidationError({"site": "Must be an integer."})

        user = self._param("user", "actor")
        if user:
            if user.isdigit():
                qs = qs.filter(actor_id=int(user))
            else:
                qs = qs.filter(actor_username=user)

        action = self._param("action")
        if action:
            qs = qs.filter(action=action)

        result = self._param("result")
        if result:
            qs = qs.filter(result=result)

        return qs
