"""Site domain (label + admin edit) and removing a site."""

import pytest
from model_bakery import baker
from rest_framework.test import APIClient

from servers.models import Server
from sitesapp.models import Site
from sitesapp.services import clean_domain, handle_docker_event

pytestmark = pytest.mark.django_db


def client_for(role):
    client = APIClient()
    client.force_authenticate(baker.make("accounts.User", role=role))
    return client


def test_clean_domain():
    assert clean_domain(" App.Example.com. ") == "app.example.com"
    for bad in ("https://app.example.com", "app.example.com/x", "localhost", "a b.com", "", None, "10.0.0.1"):
        assert clean_domain(bad) == ""


def test_domain_label_sets_site_domain():
    server = baker.make(Server)
    payload = {"container_name": "web", "labels": {"siteops.managed": "true", "siteops.domain": "Shop.example.com"}}
    site = handle_docker_event(server, "start", payload)
    assert site.domain == "shop.example.com"


def test_admin_edits_and_removes_site():
    site = baker.make(Site, container_name="web", display_name="web")
    viewer, admin = client_for("viewer"), client_for("admin")
    assert viewer.get(f"/api/sites/{site.id}/").json()["domain"] == ""
    assert viewer.patch(f"/api/sites/{site.id}/", {"domain": "a.example.com"}, format="json").status_code == 403

    assert admin.patch(f"/api/sites/{site.id}/", {"domain": "http://nope"}, format="json").status_code == 400
    ok = admin.patch(f"/api/sites/{site.id}/", {"domain": "a.example.com", "display_name": "Shop"}, format="json")
    assert ok.status_code == 200 and ok.json()["domain"] == "a.example.com" and ok.json()["display_name"] == "Shop"

    assert viewer.delete(f"/api/sites/{site.id}/").status_code == 403
    assert admin.delete(f"/api/sites/{site.id}/").status_code == 204
    assert not Site.objects.filter(pk=site.pk).exists()
