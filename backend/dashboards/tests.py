"""Saved dashboards API."""

import pytest
from django.db import IntegrityError, transaction
from model_bakery import baker
from rest_framework.test import APIClient

from dashboards.models import Dashboard

pytestmark = pytest.mark.django_db

URL = "/api/dashboards/"
FIELDS = {"id", "name", "is_default", "widgets", "layouts", "updated_at"}

WIDGETS = [
    {"id": "w1", "type": "server_metric_chart", "config": {"metric": "cpu_pct", "range": "1h"}},
    {"id": "w2", "type": "site_table"},
]
LAYOUTS = {
    "lg": [
        {"i": "w1", "x": 0, "y": 0, "w": 6, "h": 4, "moved": False, "static": False},
        {"i": "w2", "x": 6, "y": 0, "w": 6, "h": 4},
    ],
    "sm": [{"i": "w1", "x": 0, "y": 0, "w": 2, "h": 4}],
}


def client_for(role="viewer"):
    user = baker.make("accounts.User", role=role)
    client = APIClient()
    client.force_authenticate(user)
    client.user = user
    return client


def detail(pk):
    return f"{URL}{pk}/"


@pytest.fixture
def viewer():
    return client_for("viewer")


@pytest.fixture
def admin():
    return client_for("admin")


# ---------------------------------------------------------------- auth / listing


def test_requires_authentication():
    assert APIClient().get(URL).status_code == 403
    assert APIClient().post(URL, {"name": "x"}, format="json").status_code == 403


def test_first_list_creates_default_overview(viewer):
    resp = viewer.get(URL)
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    assert set(data[0]) == FIELDS
    assert data[0]["name"] == "Overview"
    assert data[0]["is_default"] is True
    assert data[0]["widgets"] == [] and data[0]["layouts"] == {}
    # Idempotent.
    assert len(viewer.get(URL).json()) == 1
    assert Dashboard.objects.filter(owner=viewer.user).count() == 1


def test_list_orders_default_first_then_name(viewer):
    Dashboard.objects.create(owner=viewer.user, name="zeta")
    Dashboard.objects.create(owner=viewer.user, name="Mid", is_default=True)
    Dashboard.objects.create(owner=viewer.user, name="alpha")
    names = [d["name"] for d in viewer.get(URL).json()]
    assert names == ["Mid", "alpha", "zeta"]


def test_existing_dashboards_without_default_are_not_supplemented(viewer):
    Dashboard.objects.create(owner=viewer.user, name="Mine")
    assert [d["name"] for d in viewer.get(URL).json()] == ["Mine"]


# ---------------------------------------------------------------- CRUD


def test_create_retrieve_patch_put_delete(viewer):
    resp = viewer.post(URL, {"name": "Ops", "widgets": WIDGETS, "layouts": LAYOUTS}, format="json")
    assert resp.status_code == 201
    created = resp.json()
    assert set(created) == FIELDS
    assert created["widgets"] == WIDGETS and created["layouts"] == LAYOUTS
    assert created["is_default"] is False
    pk = created["id"]

    got = viewer.get(detail(pk)).json()
    assert got == created

    resp = viewer.patch(detail(pk), {"widgets": WIDGETS[:1]}, format="json")
    assert resp.status_code == 200
    assert resp.json()["widgets"] == WIDGETS[:1]
    assert resp.json()["layouts"] == LAYOUTS  # untouched by PATCH
    assert resp.json()["name"] == "Ops"

    resp = viewer.patch(detail(pk), {"name": "Renamed", "layouts": {}}, format="json")
    assert resp.status_code == 200 and resp.json()["name"] == "Renamed" and resp.json()["layouts"] == {}

    resp = viewer.put(detail(pk), {"name": "Full", "widgets": [], "layouts": {}}, format="json")
    assert resp.status_code == 200 and resp.json()["name"] == "Full"
    assert viewer.put(detail(pk), {"widgets": []}, format="json").status_code == 400  # PUT needs name

    assert viewer.delete(detail(pk)).status_code == 204
    assert viewer.get(detail(pk)).status_code == 404


def test_create_defaults_and_name_validation(viewer):
    resp = viewer.post(URL, {"name": "Bare"}, format="json")
    assert resp.status_code == 201
    assert resp.json()["widgets"] == [] and resp.json()["layouts"] == {}
    assert viewer.post(URL, {}, format="json").status_code == 400
    assert viewer.post(URL, {"name": "   "}, format="json").status_code == 400
    assert viewer.post(URL, {"name": "x" * 101}, format="json").status_code == 400
    assert viewer.post(URL, {"name": "x" * 100}, format="json").status_code == 201


def test_read_only_fields_ignored(viewer):
    other = client_for()
    resp = viewer.post(URL, {"name": "Mine", "id": 999, "owner": other.user.pk}, format="json")
    assert resp.status_code == 201
    dashboard = Dashboard.objects.get(pk=resp.json()["id"])
    assert dashboard.pk != 999 and dashboard.owner == viewer.user


def test_deleting_last_dashboard_then_list_recreates_default(viewer):
    pk = viewer.get(URL).json()[0]["id"]
    assert viewer.delete(detail(pk)).status_code == 204
    assert Dashboard.objects.filter(owner=viewer.user).count() == 0
    data = viewer.get(URL).json()
    assert len(data) == 1 and data[0]["name"] == "Overview" and data[0]["is_default"] is True
    assert data[0]["id"] != pk


def test_admins_and_viewers_alike(admin, viewer):
    for client in (admin, viewer):
        assert client.post(URL, {"name": "Mine"}, format="json").status_code == 201


# ---------------------------------------------------------------- owner isolation


def test_owner_isolation(viewer):
    other = client_for("admin")
    theirs = Dashboard.objects.create(owner=other.user, name="Theirs", widgets=WIDGETS)

    assert all(d["id"] != theirs.pk for d in viewer.get(URL).json())
    assert viewer.get(detail(theirs.pk)).status_code == 404
    assert viewer.patch(detail(theirs.pk), {"name": "pwned"}, format="json").status_code == 404
    assert viewer.put(detail(theirs.pk), {"name": "pwned"}, format="json").status_code == 404
    assert viewer.delete(detail(theirs.pk)).status_code == 404
    theirs.refresh_from_db()
    assert theirs.name == "Theirs" and theirs.widgets == WIDGETS


def test_is_default_on_mine_does_not_touch_others_users(viewer):
    other = client_for()
    theirs = Dashboard.objects.create(owner=other.user, name="Theirs", is_default=True)
    resp = viewer.post(URL, {"name": "Mine", "is_default": True}, format="json")
    assert resp.status_code == 201
    theirs.refresh_from_db()
    assert theirs.is_default is True


# ---------------------------------------------------------------- is_default exclusivity


def test_setting_default_clears_others(viewer):
    overview = viewer.get(URL).json()[0]
    second = viewer.post(URL, {"name": "Second"}, format="json").json()

    resp = viewer.patch(detail(second["id"]), {"is_default": True}, format="json")
    assert resp.status_code == 200 and resp.json()["is_default"] is True
    data = viewer.get(URL).json()
    assert [(d["name"], d["is_default"]) for d in data] == [("Second", True), ("Overview", False)]

    third = viewer.post(URL, {"name": "Third", "is_default": True}, format="json").json()
    assert third["is_default"] is True
    defaults = Dashboard.objects.filter(owner=viewer.user, is_default=True)
    assert list(defaults.values_list("pk", flat=True)) == [third["id"]]

    # Re-saving the current default keeps it default.
    assert viewer.patch(detail(third["id"]), {"is_default": True}, format="json").json()["is_default"] is True
    # Unsetting is allowed (no default at all).
    assert viewer.patch(detail(third["id"]), {"is_default": False}, format="json").status_code == 200
    assert not Dashboard.objects.filter(owner=viewer.user, is_default=True).exists()
    assert overview["id"] in [d["id"] for d in viewer.get(URL).json()]


def test_db_enforces_single_default(viewer):
    Dashboard.objects.create(owner=viewer.user, name="a", is_default=True)
    with pytest.raises(IntegrityError), transaction.atomic():
        Dashboard.objects.create(owner=viewer.user, name="b", is_default=True)


# ---------------------------------------------------------------- validation


@pytest.mark.parametrize(
    "widgets",
    [
        {"id": "w1"},
        "nope",
        [1],
        [{"type": "chart"}],
        [{"id": "w1"}],
        [{"id": "", "type": "chart"}],
        [{"id": 5, "type": "chart"}],
        [{"id": "w" * 65, "type": "chart"}],
        [{"id": "w1", "type": "t" * 65}],
        [{"id": "w1", "type": "chart", "config": "x"}],
        [{"id": "w1", "type": "chart", "config": [1]}],
        [{"id": "w1", "type": "chart", "config": None}],
        [{"id": f"w{i}", "type": "chart"} for i in range(51)],
        [{"id": "w1", "type": "chart", "config": {"blob": "x" * (64 * 1024)}}],
    ],
)
def test_invalid_widgets_rejected(viewer, widgets):
    assert viewer.post(URL, {"name": "x", "widgets": widgets}, format="json").status_code == 400
    pk = viewer.get(URL).json()[0]["id"]
    assert viewer.patch(detail(pk), {"widgets": widgets}, format="json").status_code == 400


def test_widget_limits_inclusive(viewer):
    widgets = [{"id": "w" * 64, "type": "t" * 64, "config": {}}] + [
        {"id": f"w{i}", "type": "chart"} for i in range(49)
    ]
    assert viewer.post(URL, {"name": "x", "widgets": widgets}, format="json").status_code == 201


@pytest.mark.parametrize(
    "layouts",
    [
        [],
        "lg",
        {"lg": "nope"},
        {"lg": {"i": "w1"}},
        {"lg": [1]},
        {"lg": [{"x": 0, "y": 0, "w": 1, "h": 1}]},
        {"lg": [{"i": 1, "x": 0, "y": 0, "w": 1, "h": 1}]},
        {"lg": [{"i": "w" * 65, "x": 0, "y": 0, "w": 1, "h": 1}]},
        {"lg": [{"i": "w1", "y": 0, "w": 1, "h": 1}]},
        {"lg": [{"i": "w1", "x": -1, "y": 0, "w": 1, "h": 1}]},
        {"lg": [{"i": "w1", "x": 0, "y": 1001, "w": 1, "h": 1}]},
        {"lg": [{"i": "w1", "x": 0, "y": 0, "w": 1.5, "h": 1}]},
        {"lg": [{"i": "w1", "x": 0, "y": 0, "w": "2", "h": 1}]},
        {"lg": [{"i": "w1", "x": 0, "y": 0, "w": 1, "h": True}]},
        {"": [{"i": "w1", "x": 0, "y": 0, "w": 1, "h": 1}]},
        {"lg": [{"i": "w1", "x": 0, "y": 0, "w": 1, "h": 1, "pad": "x" * (64 * 1024)}]},
    ],
)
def test_invalid_layouts_rejected(viewer, layouts):
    assert viewer.post(URL, {"name": "x", "layouts": layouts}, format="json").status_code == 400
    pk = viewer.get(URL).json()[0]["id"]
    assert viewer.patch(detail(pk), {"layouts": layouts}, format="json").status_code == 400


def test_layout_bounds_inclusive(viewer):
    layouts = {"lg": [{"i": "w1", "x": 0, "y": 1000, "w": 1000, "h": 0}], "xxs": []}
    resp = viewer.post(URL, {"name": "x", "layouts": layouts}, format="json")
    assert resp.status_code == 201 and resp.json()["layouts"] == layouts
