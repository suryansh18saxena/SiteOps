"""Saved dashboards API — owner-scoped: a user only ever sees or edits their own.

GET    /api/dashboards/        list (default first, then name); creates "Overview" if none
POST   /api/dashboards/        create {name, widgets?, layouts?, is_default?}
GET/PUT/PATCH/DELETE /api/dashboards/<id>/   (another user's id -> 404)
"""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from rest_framework import generics
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from .models import Dashboard
from .serializers import DashboardSerializer

DEFAULT_DASHBOARD_NAME = "Overview"


def _clear_other_defaults(user, keep_pk=None) -> None:
    others = Dashboard.objects.filter(owner=user, is_default=True)
    if keep_pk is not None:
        others = others.exclude(pk=keep_pk)
    others.update(is_default=False)


def _ensure_default_dashboard(user) -> None:
    """Give a user with no dashboards an empty default one (the frontend seeds widgets)."""
    if Dashboard.objects.filter(owner=user).exists():
        return
    try:
        with transaction.atomic():
            # Serialize concurrent first loads for the same user (no-op on SQLite).
            get_user_model().objects.select_for_update().filter(pk=user.pk).exists()
            if not Dashboard.objects.filter(owner=user).exists():
                Dashboard.objects.create(
                    owner=user, name=DEFAULT_DASHBOARD_NAME, is_default=True, widgets=[], layouts={}
                )
    except IntegrityError:
        # A concurrent request created the default first; that's fine.
        pass


class DashboardListCreateView(generics.ListCreateAPIView):
    serializer_class = DashboardSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = None

    def get_queryset(self):
        return Dashboard.objects.filter(owner=self.request.user).order_by("-is_default", "name", "id")

    def list(self, request, *args, **kwargs):
        _ensure_default_dashboard(request.user)
        return Response(self.get_serializer(self.get_queryset(), many=True).data)

    @transaction.atomic
    def perform_create(self, serializer):
        if serializer.validated_data.get("is_default"):
            _clear_other_defaults(self.request.user)
        serializer.save(owner=self.request.user)


class DashboardDetailView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = DashboardSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return Dashboard.objects.filter(owner=self.request.user)

    @transaction.atomic
    def perform_update(self, serializer):
        if serializer.validated_data.get("is_default"):
            _clear_other_defaults(self.request.user, keep_pk=serializer.instance.pk)
        serializer.save()
