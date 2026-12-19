"""Alert list/acknowledge API, container and website checks, recovery notifications."""

from datetime import timedelta
from unittest import mock

import pytest
from django.utils import timezone
from model_bakery import baker
from rest_framework.test import APIClient

from alerts import tasks
from alerts.models import Alert
from servers.models import Server
from sitesapp.models import Site

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def pushes():
    with mock.patch("alerts.services.notify_new_alert") as new, mock.patch("alerts.services.notify_recovered") as recovered:
        yield new, recovered


def client_for(role):
    client = APIClient()
    client.force_authenticate(baker.make("accounts.User", role=role))
    return client


def online_server(**kwargs):
    return baker.make(Server, status=Server.Status.ONLINE, last_seen_at=timezone.now(), auth_token_hash="x" * 64, **kwargs)


def make_site(server, **kwargs):
    kwargs.setdefault("last_seen_at", timezone.now())
    return baker.make(Site, server=server, **kwargs)


def test_list_and_acknowledge():
    server = online_server(name="web-1")
    open_alert = baker.make(Alert, kind="server_stale", key="a", server=server, title="web-1: no heartbeat")
    baker.make(Alert, kind="server_stale", key="b", title="old", resolved_at=timezone.now())

    viewer = client_for("viewer")
    body = viewer.get("/api/alerts/").json()
    assert body["open"] == 1 and body["unacknowledged"] == 1
    assert [a["id"] for a in body["results"]] == [open_alert.id]
    assert body["results"][0]["server_name"] == "web-1"
    assert len(viewer.get("/api/alerts/?state=all").json()["results"]) == 2
    assert viewer.post(f"/api/alerts/{open_alert.id}/ack/").status_code == 403

    admin = client_for("admin")
    acked = admin.post(f"/api/alerts/{open_alert.id}/ack/").json()
    assert acked["acknowledged_at"] and acked["acknowledged_by"]
    assert admin.get("/api/alerts/").json()["unacknowledged"] == 0


def test_unauthenticated_cannot_list():
    assert APIClient().get("/api/alerts/").status_code == 403


def test_stopped_and_unhealthy_containers_are_flagged_then_recover(pushes):
    new, recovered = pushes
    server = online_server()
    stopped = make_site(server, status=Site.Status.INACTIVE, container_name="api")
    sick = make_site(server, status=Site.Status.ACTIVE, health="unhealthy", container_name="db")
    make_site(server, status=Site.Status.ACTIVE, health="healthy", container_name="ok")

    assert sorted(tasks.check_site_health()) == sorted([str(stopped.pk), str(sick.pk)])
    assert set(Alert.objects.values_list("kind", flat=True)) == {"site_down", "site_unhealthy"}
    tasks.check_site_health()
    assert new.call_count == 2  # once each, not on every run

    Site.objects.filter(pk=stopped.pk).update(status=Site.Status.ACTIVE)
    Site.objects.filter(pk=sick.pk).update(health="healthy")
    assert tasks.check_site_health() == []
    assert not Alert.objects.filter(resolved_at__isnull=True).exists()
    assert recovered.call_count == 2


def test_long_stopped_container_is_not_an_incident(pushes):
    new, _ = pushes
    make_site(online_server(), status=Site.Status.INACTIVE, last_seen_at=timezone.now() - timedelta(days=3))
    assert tasks.check_site_health() == []
    assert new.call_count == 0


def test_sites_on_an_offline_server_are_not_judged(pushes):
    new, _ = pushes
    server = baker.make(Server, status=Server.Status.OFFLINE)
    make_site(server, status=Site.Status.INACTIVE)
    assert tasks.check_site_health() == []
    assert new.call_count == 0


def test_http_check_flags_and_recovers(pushes):
    new, recovered = pushes
    site = make_site(online_server(), status=Site.Status.ACTIVE, domain="app.example.com")
    make_site(site.server, status=Site.Status.ACTIVE, domain="", container_name="nodomain")

    with mock.patch("alerts.services.check_http", return_value="HTTP 502") as check:
        assert tasks.check_site_http() == ["app.example.com"]
        check.assert_called_once_with("app.example.com")
    alert = Alert.objects.get(kind="site_http")
    assert alert.site_id == site.pk and "HTTP 502" in alert.message

    with mock.patch("alerts.services.check_http", return_value=None):
        assert tasks.check_site_http() == []
    assert recovered.call_count == 1 and new.call_count == 1


def test_ssl_expiry_uses_site_domain():
    make_site(online_server(), status=Site.Status.ACTIVE, domain="app.example.com")
    soon = timezone.now() + timedelta(days=3)
    with mock.patch("alerts.services.get_certificate_expiry", return_value=soon):
        assert tasks.check_ssl_expiry() == ["app.example.com"]
