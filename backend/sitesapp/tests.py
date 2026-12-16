from django.test import TestCase
from model_bakery import baker
from rest_framework.test import APIClient

from servers.models import Server

from .models import Site
from .services import handle_docker_event


class HandleDockerEventTests(TestCase):
    def setUp(self):
        self.server = baker.make(Server, name="web-1")

    def _start_payload(self, container_name="myclient_web_1", compose_project="myclient"):
        return {
            "event": "start",
            "container_id": "abc123",
            "container_name": container_name,
            "labels": {
                "siteops.managed": "true",
                "com.docker.compose.project": compose_project,
            },
        }

    def test_managed_container_start_creates_active_site(self):
        site = handle_docker_event(self.server, "start", self._start_payload())

        self.assertIsNotNone(site)
        self.assertEqual(Site.objects.count(), 1)
        site.refresh_from_db()
        self.assertEqual(site.server_id, self.server.id)
        self.assertEqual(site.container_name, "myclient_web_1")
        self.assertEqual(site.compose_project, "myclient")
        self.assertEqual(site.status, Site.Status.ACTIVE)
        self.assertIsNotNone(site.last_seen_at)
        self.assertEqual(site.display_name, "myclient_web_1")

    def test_start_then_stop_marks_inactive_without_deleting(self):
        handle_docker_event(self.server, "start", self._start_payload())
        stop_payload = self._start_payload()
        stop_payload["event"] = "die"

        site = handle_docker_event(self.server, "die", stop_payload)

        self.assertIsNotNone(site)
        self.assertEqual(Site.objects.count(), 1)
        site.refresh_from_db()
        self.assertEqual(site.status, Site.Status.INACTIVE)

    def test_start_is_idempotent_and_updates_in_place(self):
        handle_docker_event(self.server, "start", self._start_payload())
        handle_docker_event(self.server, "start", self._start_payload())

        self.assertEqual(Site.objects.count(), 1)

    def test_container_without_siteops_label_creates_site(self):
        payload = self._start_payload()
        payload["labels"] = {}

        site = handle_docker_event(self.server, "start", payload)

        self.assertIsNotNone(site)
        self.assertEqual(site.status, Site.Status.ACTIVE)

    def test_opted_out_container_is_ignored(self):
        payload = self._start_payload()
        payload["labels"] = {"siteops.managed": "false"}

        site = handle_docker_event(self.server, "start", payload)

        self.assertIsNone(site)
        self.assertEqual(Site.objects.count(), 0)

    def test_stop_for_unknown_container_is_noop(self):
        payload = self._start_payload()
        payload["event"] = "die"

        site = handle_docker_event(self.server, "die", payload)

        self.assertIsNone(site)
        self.assertEqual(Site.objects.count(), 0)

    def test_falls_back_to_payload_event_when_event_type_missing(self):
        payload = self._start_payload()

        site = handle_docker_event(self.server, None, payload)

        self.assertIsNotNone(site)
        self.assertEqual(site.status, Site.Status.ACTIVE)

    def test_unrelated_event_type_is_ignored(self):
        payload = self._start_payload()
        payload["event"] = "exec_create"

        site = handle_docker_event(self.server, "exec_create", payload)

        self.assertIsNone(site)
        self.assertEqual(Site.objects.count(), 0)


class SiteApiTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = baker.make("accounts.User", role="admin")
        self.client.force_authenticate(user=self.user)

    def test_dashboard_shape(self):
        server = baker.make(Server, name="web-1", status=Server.Status.ONLINE)
        baker.make(
            Site,
            server=server,
            container_name="site_a",
            display_name="Site A",
            status=Site.Status.ACTIVE,
            _quantity=1,
        )
        baker.make(
            Site,
            server=server,
            container_name="site_b",
            display_name="Site B",
            status=Site.Status.INACTIVE,
            _quantity=1,
        )
        # a server with no sites yet should still show up
        baker.make(Server, name="web-2", status=Server.Status.OFFLINE)

        response = self.client.get("/api/sites/dashboard/")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertIn("servers", body)
        self.assertEqual(len(body["servers"]), 2)

        by_name = {row["name"]: row for row in body["servers"]}
        self.assertIn("web-1", by_name)
        self.assertIn("web-2", by_name)

        web1 = by_name["web-1"]
        self.assertEqual(web1["status"], Server.Status.ONLINE)
        self.assertIn("last_seen_at", web1)
        self.assertIn("last_metrics", web1)
        self.assertEqual(len(web1["sites"]), 2)
        site_names = {s["display_name"] for s in web1["sites"]}
        self.assertEqual(site_names, {"Site A", "Site B"})
        statuses = {s["display_name"]: s["status"] for s in web1["sites"]}
        self.assertEqual(statuses["Site A"], "active")
        self.assertEqual(statuses["Site B"], "inactive")

        web2 = by_name["web-2"]
        self.assertEqual(web2["sites"], [])

    def test_dashboard_requires_auth(self):
        self.client.force_authenticate(user=None)
        response = self.client.get("/api/sites/dashboard/")
        self.assertEqual(response.status_code, 403)

    def test_site_detail(self):
        server = baker.make(Server, name="web-1")
        site = baker.make(
            Site,
            server=server,
            container_name="site_a",
            display_name="Site A",
            compose_project="clienta",
            status=Site.Status.ACTIVE,
        )

        response = self.client.get(f"/api/sites/{site.id}/")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["id"], site.id)
        self.assertEqual(body["display_name"], "Site A")
        self.assertEqual(body["compose_project"], "clienta")
        self.assertEqual(body["status"], "active")
        self.assertEqual(body["server_name"], "web-1")

    def test_site_detail_404(self):
        response = self.client.get("/api/sites/999999/")
        self.assertEqual(response.status_code, 404)
