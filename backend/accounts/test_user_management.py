"""User management, password change and 2FA enrol/disable endpoints."""

import pytest
from django_otp.oath import TOTP
from django_otp.plugins.otp_totp.models import TOTPDevice
from model_bakery import baker
from rest_framework.test import APIClient

from accounts.models import User
from audit.models import AuditLogEntry

pytestmark = pytest.mark.django_db
PASSWORD = "correct-horse-battery-staple"


def make_user(role="viewer", **kwargs):
    user = baker.make(User, role=role, **kwargs)
    user.set_password(PASSWORD)
    user.save()
    return user


def logged_in(user):
    client = APIClient()
    response = client.post("/api/accounts/login/", {"username": user.username, "password": PASSWORD}, format="json")
    assert response.status_code == 200
    return client


@pytest.fixture
def admin():
    return make_user(role="admin")


def test_viewers_cannot_manage_users(admin):
    client = logged_in(make_user())
    assert client.get("/api/accounts/users/").status_code == 403
    assert client.post("/api/accounts/users/", {"username": "x", "password": PASSWORD}, format="json").status_code == 403


def test_admin_creates_lists_and_updates_users(admin):
    client = logged_in(admin)
    created = client.post(
        "/api/accounts/users/", {"username": "dana", "role": "viewer", "password": "a-long-unique-passphrase"}, format="json"
    )
    assert created.status_code == 201
    dana = User.objects.get(username="dana")
    assert dana.check_password("a-long-unique-passphrase") and dana.role == "viewer"
    assert {u["username"] for u in client.get("/api/accounts/users/").json()} == {admin.username, "dana"}

    updated = client.patch(f"/api/accounts/users/{dana.id}/", {"role": "admin", "is_active": False}, format="json")
    assert updated.status_code == 200
    dana.refresh_from_db()
    assert dana.role == "admin" and dana.is_active is False
    assert set(AuditLogEntry.objects.values_list("action", flat=True)) >= {"user_create", "user_update"}


def test_weak_password_is_rejected(admin):
    client = logged_in(admin)
    response = client.post("/api/accounts/users/", {"username": "dana", "password": "12345"}, format="json")
    assert response.status_code == 400 and "password" in response.json()


def test_admin_cannot_lock_themselves_out(admin):
    client = logged_in(admin)
    assert client.patch(f"/api/accounts/users/{admin.id}/", {"role": "viewer"}, format="json").status_code == 400
    assert client.patch(f"/api/accounts/users/{admin.id}/", {"is_active": False}, format="json").status_code == 400
    assert client.delete(f"/api/accounts/users/{admin.id}/").status_code == 400


def test_user_changes_need_fresh_auth(admin):
    client = logged_in(admin)
    session = client.session
    session["reauth_at"] = "2000-01-01T00:00:00+00:00"
    session.save()
    response = client.post("/api/accounts/users/", {"username": "dana", "password": PASSWORD}, format="json")
    assert response.status_code == 403 and response.json()["code"] == "reauth_required"


def test_admin_resets_password_and_two_factor(admin):
    target = make_user()
    TOTPDevice.objects.create(user=target, name="default", confirmed=True)
    client = logged_in(admin)
    response = client.patch(
        f"/api/accounts/users/{target.id}/",
        {"password": "another-long-passphrase-9", "reset_two_factor": True},
        format="json",
    )
    assert response.status_code == 200 and response.json()["two_factor_enabled"] is False
    target.refresh_from_db()
    assert target.check_password("another-long-passphrase-9")


def test_delete_user(admin):
    target = make_user()
    client = logged_in(admin)
    assert client.delete(f"/api/accounts/users/{target.id}/").status_code == 204
    assert not User.objects.filter(pk=target.pk).exists()


def test_change_own_password_keeps_session():
    user = make_user()
    client = logged_in(user)
    wrong = client.post(
        "/api/accounts/password/", {"current_password": "nope", "new_password": "a-brand-new-passphrase-1"}, format="json"
    )
    assert wrong.status_code == 400
    ok = client.post(
        "/api/accounts/password/", {"current_password": PASSWORD, "new_password": "a-brand-new-passphrase-1"}, format="json"
    )
    assert ok.status_code == 204
    assert client.get("/api/accounts/me/").status_code == 200
    user.refresh_from_db()
    assert user.check_password("a-brand-new-passphrase-1")


def test_two_factor_enrol_and_disable():
    user = make_user()
    client = logged_in(user)
    setup = client.post("/api/accounts/2fa/setup/").json()
    assert setup["otpauth_url"].startswith("otpauth://") and "<svg" in setup["qr_svg"]

    device = TOTPDevice.objects.get(user=user)
    totp = TOTP(device.bin_key, device.step, device.t0, device.digits, device.drift)
    assert client.post("/api/accounts/2fa/verify/", {"token": f"{totp.token():06d}"}, format="json").status_code == 200
    assert client.get("/api/accounts/me/").json()["two_factor_enabled"] is True

    assert client.post("/api/accounts/2fa/disable/").status_code == 200
    assert client.get("/api/accounts/me/").json()["two_factor_enabled"] is False
