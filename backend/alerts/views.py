from django.conf import settings
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from django.utils import timezone

from accounts.permissions import IsAdmin
from accounts.tenancy import scoped_or_404
from audit.services import log_action

from . import services
from .models import Alert, PushSubscription
from .serializers import AlertSerializer, PushSubscriptionSerializer, UnsubscribeSerializer

MAX_ALERTS = 200

# All views rely on the project defaults: session auth + IsAuthenticated.


class VapidPublicKeyView(APIView):
    """GET /api/alerts/vapid-public-key/ — the key the browser needs to subscribe."""

    def get(self, request):
        return Response({"public_key": settings.WEBPUSH_VAPID_PUBLIC_KEY})


class SubscribeView(APIView):
    """POST /api/alerts/subscribe/ — store this browser's push subscription.

    Body is `PushSubscription.toJSON()`: `{"endpoint": ..., "keys": {"p256dh", "auth"}}`.
    Re-posting the same endpoint updates it (and assigns it to the current user).
    """

    def post(self, request):
        serializer = PushSubscriptionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        subscription, created = PushSubscription.objects.update_or_create(
            endpoint=data["endpoint"],
            defaults={
                "user": request.user,
                "p256dh": data["keys"]["p256dh"],
                "auth": data["keys"]["auth"],
                "user_agent": request.META.get("HTTP_USER_AGENT", "")[:255],
            },
        )
        return Response(
            {"id": subscription.id, "endpoint": subscription.endpoint, "created": created},
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class UnsubscribeView(APIView):
    """POST /api/alerts/unsubscribe/ — remove one of your own subscriptions."""

    def post(self, request):
        serializer = UnsubscribeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        deleted, _ = PushSubscription.objects.filter(
            user=request.user, endpoint=serializer.validated_data["endpoint"]
        ).delete()
        return Response({"deleted": deleted})


class TestPushView(APIView):
    """POST /api/alerts/test/ — send a test push to your own subscriptions."""

    def post(self, request):
        if not services.vapid_configured():
            return Response(
                {"detail": "Web Push is not configured (WEBPUSH_VAPID_* keys are missing)."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        subscriptions = list(PushSubscription.objects.filter(user=request.user))
        if not subscriptions:
            return Response(
                {"detail": "You have no push subscriptions. Enable notifications first."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        sent = sum(
            1
            for subscription in subscriptions
            if services.send_push_notification(
                subscription, "SiteOps test notification", "Push alerts are working."
            )
        )
        failed = len(subscriptions) - sent
        return Response(
            {"sent": sent, "failed": failed},
            status=status.HTTP_200_OK if sent else status.HTTP_502_BAD_GATEWAY,
        )


class AlertListView(APIView):
    """GET /api/alerts/?state=open|resolved|all[&server=<uuid>] — the caller's workspace
    only, newest first, at most 200.

    Response: ``{"open": <count of open alerts>, "unacknowledged": <count>, "results": [...]}``.
    """

    def get(self, request):
        state = request.query_params.get("state", "open")
        scoped = Alert.objects.for_user(request.user)
        alerts = scoped.select_related("server", "site", "acknowledged_by")
        if state == "open":
            alerts = alerts.filter(resolved_at__isnull=True)
        elif state == "resolved":
            alerts = alerts.filter(resolved_at__isnull=False)
        server = request.query_params.get("server")
        if server:
            try:
                alerts = alerts.filter(server_id=server)
                alerts.exists()
            except Exception:  # malformed uuid
                alerts = Alert.objects.none()
        open_alerts = scoped.filter(resolved_at__isnull=True)
        return Response(
            {
                "open": open_alerts.count(),
                "unacknowledged": open_alerts.filter(acknowledged_at__isnull=True).count(),
                "results": AlertSerializer(alerts.order_by("-created_at")[:MAX_ALERTS], many=True).data,
            }
        )


class AlertAcknowledgeView(APIView):
    """POST /api/alerts/<id>/ack/ — mark an open alert as seen (admins; own workspace, else 404)."""

    permission_classes = [IsAdmin]

    def post(self, request, alert_id):
        alert = scoped_or_404(Alert, request.user, pk=alert_id)
        if alert.acknowledged_at is None:
            alert.acknowledged_at = timezone.now()
            alert.acknowledged_by = request.user
            alert.save(update_fields=["acknowledged_at", "acknowledged_by"])
            log_action(request.user, "alert_ack", server=alert.server_id, detail=alert.title)
        return Response(AlertSerializer(alert).data)
