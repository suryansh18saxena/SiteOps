from datetime import timedelta
from unittest import mock

import pytest
from django.utils import timezone
from model_bakery import baker
from pywebpush import WebPushException
from rest_framework.test import APIClient

from alerts import services, tasks
from alerts.models import Alert, PushSubscription
from servers.models import Server
from sitesapp.models import Site

pytestmark = pytest.mark.django_db

ENDPOINT = "https://push.example.com/v1/abcd"
SUBSCRIPTION_JSON = {
    "endpoint": ENDPOINT,
    "expirationTime": None,
    "keys": {"p256dh": "BPubKey123", "auth": "authSecret"},
}


@pytest.fixture
def vapid(settings):
    settings.WEBPUSH_VAPID_PUBLIC_KEY = "public-key"
    settings.WEBPUSH_VAPID_PRIVATE_KEY = "private-key"
    settings.WEBPUSH_VAPID_ADMIN_EMAIL = "ops@example.com"


@pytest.fixture
def notify():
    """Replace push fan-out so task tests never touch pywebpush."""
    with mock.patch("alerts.services.notify_new_alert", return_value=0) as patched:
        yield patched


@pytest.fixture
def user():
    return baker.make("accounts.User")


@pytest.fixture
def client(user):
    api = APIClient()
    api.force_authenticate(user=user)
    return api


def make_server(**kwargs):
    kwargs.setdefault("status", Server.Status.ONLINE)
    kwargs.setdefault("last_seen_at", timezone.now())
    # An enrolled server; one with no auth token hash was disconnected by an admin.
    kwargs.setdefault("auth_token_hash", "x" * 64)
    return baker.make(Server, **kwargs)


# --- check_server_health ---------------------------------------------------


def test_server_health_flags_only_stale_online_servers(notify):
    stale_after = tasks.DEFAULTS["ALERTS_SERVER_STALE_SECONDS"]
    now = timezone.now()
    stale = make_server(last_seen_at=now - timedelta(seconds=stale_after + 30))
    make_server(last_seen_at=now - timedelta(seconds=stale_after - 30))  # fresh
    make_server(status=Server.Status.OFFLINE, last_seen_at=now - timedelta(days=1))
    make_server(status=Server.Status.PENDING, last_seen_at=None)

    assert tasks.check_server_health.delay().get() == [str(stale.id)]

    alert = Alert.objects.get()
    assert alert.kind == Alert.Kind.SERVER_STALE
    assert alert.server == stale
    notify.assert_called_once()


def test_server_health_boundary(notify, settings):
    settings.ALERTS_SERVER_STALE_SECONDS = 100
    now = timezone.now()
    with mock.patch("alerts.tasks.timezone.now", return_value=now):
        make_server(name="exact", last_seen_at=now - timedelta(seconds=100))
        over = make_server(name="over", last_seen_at=now - timedelta(seconds=101))
        assert tasks.check_server_health() == [str(over.id)]


def test_server_health_notifies_once_then_resolves(notify):
    server = make_server(last_seen_at=timezone.now() - timedelta(hours=1))

    tasks.check_server_health()
    tasks.check_server_health()
    assert Alert.objects.count() == 1
    assert notify.call_count == 1

    server.last_seen_at = timezone.now()
    server.save()
    assert tasks.check_server_health() == []
    assert Alert.objects.get().resolved_at is not None

    # A recurrence opens (and notifies) a fresh alert.
    server.last_seen_at = timezone.now() - timedelta(hours=1)
    server.save()
    tasks.check_server_health()
    assert Alert.objects.count() == 2
    assert notify.call_count == 2


# --- check_resource_thresholds --------------------------------------------


@pytest.mark.parametrize(
    "disk_pct, flagged",
    [(89.9, False), (90, True), (90.0, True), (97.5, True)],
)
def test_resource_threshold_boundary(notify, disk_pct, flagged):
    server = make_server(last_metrics={"cpu_pct": 5, "mem_pct": 40, "disk_pct": disk_pct})

    result = tasks.check_resource_thresholds.delay().get()

    assert result == ([f"{server.id}:disk_pct"] if flagged else [])
    assert Alert.objects.filter(kind=Alert.Kind.RESOURCE_THRESHOLD).exists() is flagged
    assert notify.called is flagged


def test_resource_thresholds_one_alert_per_metric(notify):
    server = make_server(last_metrics={"cpu_pct": 99, "mem_pct": 95, "disk_pct": 10})

    assert sorted(tasks.check_resource_thresholds()) == sorted(
        [f"{server.id}:cpu_pct", f"{server.id}:mem_pct"]
    )
    assert notify.call_count == 2


def test_resource_thresholds_ignore_missing_bad_and_offline_metrics(notify):
    make_server(last_metrics={})
    make_server(last_metrics={"disk_pct": "full", "cpu_pct": None})
    make_server(status=Server.Status.OFFLINE, last_metrics={"disk_pct": 99})

    assert tasks.check_resource_thresholds() == []
    assert not Alert.objects.exists()


def test_resource_threshold_resolves_when_usage_drops(notify):
    server = make_server(last_metrics={"disk_pct": 95})
    tasks.check_resource_thresholds()
    tasks.check_resource_thresholds()
    assert notify.call_count == 1

    server.last_metrics = {"disk_pct": 50}
    server.save()
    tasks.check_resource_thresholds()
    assert Alert.objects.get().resolved_at is not None


# --- check_agent_disconnected ---------------------------------------------


def test_agent_disconnected_flags_offline_only(notify):
    offline = make_server(status=Server.Status.OFFLINE)
    make_server(status=Server.Status.ONLINE)
    make_server(status=Server.Status.PENDING, last_seen_at=None)

    assert tasks.check_agent_disconnected.delay().get() == [str(offline.id)]
    assert Alert.objects.get().kind == Alert.Kind.AGENT_DISCONNECTED


def test_agent_disconnected_notifies_once_per_flip(notify):
    server = make_server(status=Server.Status.OFFLINE, last_seen_at=None)
    tasks.check_agent_disconnected()
    tasks.check_agent_disconnected()
    assert notify.call_count == 1

    server.status = Server.Status.ONLINE
    server.save()
    assert tasks.check_agent_disconnected() == []
    assert Alert.objects.get().resolved_at is not None

    server.status = Server.Status.OFFLINE
    server.save()
    tasks.check_agent_disconnected()
    assert notify.call_count == 2


# --- check_ssl_expiry ------------------------------------------------------


def test_ssl_expiry_skips_sites_without_hostname_and_makes_no_network_call(notify):
    baker.make(Site, server=make_server(), _quantity=2)

    with mock.patch("alerts.services.get_certificate_expiry") as cert_check:
        assert tasks.check_ssl_expiry.delay().get() == []

    cert_check.assert_not_called()
    assert not Alert.objects.exists()


@pytest.mark.parametrize("days_left, flagged", [(15, False), (14, True), (1, True), (-2, True)])
def test_ssl_expiry_boundary(notify, days_left, flagged):
    baker.make(Site, server=make_server())
    now = timezone.now()
    expires_at = now + timedelta(days=days_left) + (timedelta(seconds=1) if days_left == 15 else timedelta())

    with (
        mock.patch("alerts.tasks.timezone.now", return_value=now),
        mock.patch("alerts.services.get_site_hostname", return_value="shop.example.com"),
        mock.patch("alerts.services.get_certificate_expiry", return_value=expires_at) as cert_check,
    ):
        result = tasks.check_ssl_expiry()

    cert_check.assert_called_once_with("shop.example.com")
    assert result == (["shop.example.com"] if flagged else [])
    assert notify.called is flagged


def test_ssl_expiry_failed_check_does_not_flag_or_resolve(notify):
    baker.make(Site, server=make_server())
    baker.make(Alert, kind=Alert.Kind.SSL_EXPIRY, key="shop.example.com", resolved_at=None)

    with (
        mock.patch("alerts.services.get_site_hostname", return_value="shop.example.com"),
        mock.patch("alerts.services.get_certificate_expiry", return_value=None),
    ):
        assert tasks.check_ssl_expiry() == []

    assert Alert.objects.get().resolved_at is None
    notify.assert_not_called()


def test_get_certificate_expiry_returns_none_on_network_error():
    with mock.patch("alerts.services.socket.create_connection", side_effect=OSError("down")):
        assert services.get_certificate_expiry("shop.example.com") is None


# --- send_push_notification ------------------------------------------------


def test_send_push_notification_calls_webpush(vapid, user):
    subscription = baker.make(
        PushSubscription, user=user, endpoint=ENDPOINT, p256dh="BPubKey123", auth="authSecret"
    )

    with mock.patch("alerts.services.webpush") as webpush:
        assert services.send_push_notification(subscription, "Title", "Body") is True

    kwargs = webpush.call_args.kwargs
    assert kwargs["subscription_info"] == {
        "endpoint": ENDPOINT,
        "keys": {"p256dh": "BPubKey123", "auth": "authSecret"},
    }
    assert kwargs["data"] == '{"title": "Title", "body": "Body"}'
    assert kwargs["vapid_private_key"] == "private-key"
    assert kwargs["vapid_claims"] == {"sub": "mailto:ops@example.com"}
    assert kwargs["timeout"] > 0


def test_send_push_notification_without_vapid_key_does_not_send(settings, user):
    settings.WEBPUSH_VAPID_PRIVATE_KEY = ""
    subscription = baker.make(PushSubscription, user=user, endpoint=ENDPOINT)

    with mock.patch("alerts.services.webpush") as webpush:
        assert services.send_push_notification(subscription, "T", "B") is False

    webpush.assert_not_called()


@pytest.mark.parametrize("status_code, deleted", [(410, True), (404, True), (500, False)])
def test_send_push_notification_failure(vapid, user, status_code, deleted):
    subscription = baker.make(PushSubscription, user=user, endpoint=ENDPOINT)
    error = WebPushException("push failed", response=mock.Mock(status_code=status_code))

    with mock.patch("alerts.services.webpush", side_effect=error):
        assert services.send_push_notification(subscription, "T", "B") is False

    assert PushSubscription.objects.filter(pk=subscription.pk).exists() is not deleted


def test_send_push_notification_swallows_unexpected_errors(vapid, user):
    subscription = baker.make(PushSubscription, user=user, endpoint=ENDPOINT)

    with mock.patch("alerts.services.webpush", side_effect=ValueError("bad key")):
        assert services.send_push_notification(subscription, "T", "B") is False


def test_new_alert_pushes_to_every_subscription(vapid):
    baker.make(PushSubscription, _quantity=3)
    make_server(name="web-1", status=Server.Status.OFFLINE)

    with mock.patch("alerts.services.webpush") as webpush:
        tasks.check_agent_disconnected()

    assert webpush.call_count == 3
    assert "web-1" in webpush.call_args.kwargs["data"]


# --- API -------------------------------------------------------------------


def test_subscribe_stores_subscription(client, user):
    response = client.post("/api/alerts/subscribe/", SUBSCRIPTION_JSON, format="json")

    assert response.status_code == 201
    subscription = PushSubscription.objects.get()
    assert subscription.user == user
    assert subscription.endpoint == ENDPOINT
    assert subscription.p256dh == "BPubKey123"
    assert subscription.auth == "authSecret"


def test_subscribe_same_endpoint_updates_instead_of_duplicating(client, user):
    other = baker.make("accounts.User")
    baker.make(PushSubscription, user=other, endpoint=ENDPOINT, p256dh="old", auth="old")

    response = client.post("/api/alerts/subscribe/", SUBSCRIPTION_JSON, format="json")

    assert response.status_code == 200
    subscription = PushSubscription.objects.get()
    assert subscription.user == user
    assert subscription.p256dh == "BPubKey123"


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"endpoint": ENDPOINT},
        {"endpoint": ENDPOINT, "keys": {"p256dh": "x"}},
        {"endpoint": "http://insecure.example.com/x", "keys": {"p256dh": "x", "auth": "y"}},
        {"endpoint": "not-a-url", "keys": {"p256dh": "x", "auth": "y"}},
    ],
)
def test_subscribe_rejects_invalid_body(client, body):
    response = client.post("/api/alerts/subscribe/", body, format="json")

    assert response.status_code == 400
    assert not PushSubscription.objects.exists()


@pytest.mark.parametrize(
    "method, path",
    [
        ("post", "/api/alerts/subscribe/"),
        ("post", "/api/alerts/unsubscribe/"),
        ("post", "/api/alerts/test/"),
        ("get", "/api/alerts/vapid-public-key/"),
    ],
)
def test_endpoints_require_login(method, path):
    data = SUBSCRIPTION_JSON if method == "post" else None
    response = getattr(APIClient(), method)(path, data, format="json")

    assert response.status_code in (401, 403)
    assert not PushSubscription.objects.exists()


def test_unsubscribe_only_removes_own_subscription(client, user):
    baker.make(PushSubscription, user=user, endpoint=ENDPOINT)
    theirs = baker.make(PushSubscription, endpoint="https://push.example.com/v1/other")

    assert client.post("/api/alerts/unsubscribe/", {"endpoint": theirs.endpoint}, format="json").data == {
        "deleted": 0
    }
    assert client.post("/api/alerts/unsubscribe/", {"endpoint": ENDPOINT}, format="json").data == {"deleted": 1}
    assert list(PushSubscription.objects.all()) == [theirs]


def test_vapid_public_key(client, vapid):
    response = client.get("/api/alerts/vapid-public-key/")

    assert response.status_code == 200
    assert response.data == {"public_key": "public-key"}


def test_test_push_sends_only_to_own_subscriptions(client, user, vapid):
    mine = baker.make(PushSubscription, user=user, endpoint=ENDPOINT)
    baker.make(PushSubscription, endpoint="https://push.example.com/v1/other")

    with mock.patch("alerts.services.webpush") as webpush:
        response = client.post("/api/alerts/test/")

    assert response.status_code == 200
    assert response.data == {"sent": 1, "failed": 0}
    webpush.assert_called_once()
    assert webpush.call_args.kwargs["subscription_info"]["endpoint"] == mine.endpoint


def test_test_push_without_subscription(client, vapid):
    with mock.patch("alerts.services.webpush") as webpush:
        response = client.post("/api/alerts/test/")

    assert response.status_code == 400
    webpush.assert_not_called()


def test_test_push_without_vapid_config(client, user, settings):
    settings.WEBPUSH_VAPID_PRIVATE_KEY = ""
    baker.make(PushSubscription, user=user, endpoint=ENDPOINT)

    assert client.post("/api/alerts/test/").status_code == 503


def test_test_push_reports_delivery_failure(client, user, vapid):
    baker.make(PushSubscription, user=user, endpoint=ENDPOINT)
    error = WebPushException("push failed", response=mock.Mock(status_code=500))

    with mock.patch("alerts.services.webpush", side_effect=error):
        response = client.post("/api/alerts/test/")

    assert response.status_code == 502
    assert response.data == {"sent": 0, "failed": 1}


# --- stale servers flip to offline, one notification per outage --------------


def test_stale_server_is_marked_offline_and_notified_once(notify):
    stale = make_server(last_seen_at=timezone.now() - timedelta(minutes=10))
    assert tasks.check_server_health() == [str(stale.id)]
    stale.refresh_from_db()
    assert stale.status == Server.Status.OFFLINE
    # The follow-up runs keep the alert open and do not notify again for the same outage.
    assert tasks.check_server_health() == [str(stale.id)]
    assert tasks.check_agent_disconnected() == []
    assert notify.call_count == 1
    assert Alert.objects.filter(resolved_at__isnull=True).count() == 1


def test_stale_alert_resolves_when_server_reports_again(notify):
    server = make_server(last_seen_at=timezone.now() - timedelta(minutes=10))
    tasks.check_server_health()
    Server.objects.filter(pk=server.pk).update(status=Server.Status.ONLINE, last_seen_at=timezone.now())
    assert tasks.check_server_health() == []
    assert not Alert.objects.filter(resolved_at__isnull=True).exists()


def test_admin_disconnected_server_is_not_an_incident(notify):
    make_server(status=Server.Status.OFFLINE, auth_token_hash="")
    assert tasks.check_agent_disconnected() == []
    assert notify.call_count == 0
