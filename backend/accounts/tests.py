from datetime import timedelta
from unittest import mock

import pytest
from django.utils import timezone
from django_otp.oath import totp
from django_otp.plugins.otp_totp.models import TOTPDevice
from model_bakery import baker
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.test import APIClient, APIRequestFactory, force_authenticate
from rest_framework.views import APIView

from accounts.models import User
from accounts.permissions import (
    REAUTH_SESSION_KEY,
    FreshAuthRequired,
    IsAdmin,
    IsAdminOrReadOnly,
    require_fresh_auth,
)

pytestmark = pytest.mark.django_db

PASSWORD = "s3cret-Passw0rd!"


def make_user(role=User.Role.VIEWER, **kwargs):
    user = baker.make(User, role=role, is_active=True, **kwargs)
    user.set_password(PASSWORD)
    user.save()
    return user


def make_device(user, confirmed=True):
    return TOTPDevice.objects.create(user=user, name="default", confirmed=confirmed)


def code_for(device, offset=0):
    return f"{totp(device.bin_key, step=device.step, t0=device.t0, digits=device.digits, drift=offset):06d}"


@pytest.fixture(autouse=True)
def audit_log():
    with mock.patch("accounts.views.log_action") as m:
        yield m


@pytest.fixture
def client():
    return APIClient()


def login(client, user, **extra):
    return client.post(
        "/api/accounts/login/",
        {"username": user.username, "password": PASSWORD, **extra},
        format="json",
    )


# ---------------------------------------------------------------- login/logout


def test_login_success_sets_session_and_returns_user(client, audit_log):
    user = make_user(role=User.Role.ADMIN)
    res = login(client, user)
    assert res.status_code == 200
    assert res.json()["username"] == user.username
    assert res.json()["role"] == "admin"
    assert "sessionid" in res.cookies
    assert client.get("/api/accounts/me/").status_code == 200
    audit_log.assert_called_with(actor=user, action="login", result="success")


def test_login_wrong_password(client, audit_log):
    user = make_user()
    res = client.post(
        "/api/accounts/login/", {"username": user.username, "password": "nope"}, format="json"
    )
    assert res.status_code == 400
    assert "sessionid" not in res.cookies
    assert client.get("/api/accounts/me/").status_code == 403
    assert audit_log.call_args.kwargs["action"] == "login_failed"


def test_login_unknown_user_and_missing_fields(client):
    res = client.post("/api/accounts/login/", {"username": "ghost", "password": "x"}, format="json")
    assert res.status_code == 400
    assert client.post("/api/accounts/login/", {"username": "ghost"}, format="json").status_code == 400


def test_login_inactive_user_rejected(client):
    user = make_user()
    user.is_active = False
    user.save()
    assert login(client, user).status_code == 400


def test_me_requires_auth_and_returns_role(client):
    assert client.get("/api/accounts/me/").status_code == 403
    user = make_user(role=User.Role.VIEWER)
    login(client, user)
    body = client.get("/api/accounts/me/").json()
    expected = {"id": user.id, "username": user.username, "email": user.email, "role": "viewer"}
    assert {key: body[key] for key in expected} == expected
    assert body["two_factor_enabled"] is False


def test_logout(client, audit_log):
    user = make_user()
    login(client, user)
    res = client.post("/api/accounts/logout/")
    assert res.status_code == 204
    assert client.get("/api/accounts/me/").status_code == 403
    audit_log.assert_called_with(actor=user, action="logout", result="success")


def test_logout_requires_auth(client):
    assert client.post("/api/accounts/logout/").status_code == 403


# ------------------------------------------------------------------------ 2FA


def test_login_with_otp_device_requires_second_step(client):
    user = make_user()
    device = make_device(user)

    res = login(client, user)
    assert res.status_code == 200
    assert res.json() == {"otp_required": True}
    # Password alone must NOT authenticate the session.
    assert client.get("/api/accounts/me/").status_code == 403

    res = login(client, user, otp_token=code_for(device))
    assert res.status_code == 200
    assert res.json()["username"] == user.username
    assert client.get("/api/accounts/me/").status_code == 200


def test_login_with_wrong_otp_code_rejected(client):
    user = make_user()
    device = make_device(user)
    wrong = f"{(int(code_for(device)) + 1) % 1000000:06d}"
    res = login(client, user, otp_token=wrong)
    assert res.status_code == 400
    assert res.json()["otp_required"] is True
    assert client.get("/api/accounts/me/").status_code == 403


def test_otp_code_without_valid_password_rejected(client):
    user = make_user()
    device = make_device(user)
    res = client.post(
        "/api/accounts/login/",
        {"username": user.username, "password": "nope", "otp_token": code_for(device)},
        format="json",
    )
    assert res.status_code == 400
    assert "otp_required" not in res.json()


def test_unconfirmed_device_does_not_gate_login(client):
    user = make_user()
    make_device(user, confirmed=False)
    res = login(client, user)
    assert res.status_code == 200
    assert res.json()["username"] == user.username


def test_2fa_setup_and_verify_flow(client):
    user = make_user()
    login(client, user)

    res = client.post("/api/accounts/2fa/setup/")
    assert res.status_code == 201
    body = res.json()
    assert body["otpauth_url"].startswith("otpauth://totp/")
    assert body["secret"]
    device = TOTPDevice.objects.get(user=user)
    assert device.confirmed is False

    bad = f"{(int(code_for(device)) + 1) % 1000000:06d}"
    assert client.post("/api/accounts/2fa/verify/", {"token": bad}, format="json").status_code == 400
    device.refresh_from_db()
    assert device.confirmed is False
    # django-otp throttles after a failed attempt; clear it for the retry.
    device.throttle_reset()

    res = client.post("/api/accounts/2fa/verify/", {"token": code_for(device)}, format="json")
    assert res.status_code == 200
    device.refresh_from_db()
    assert device.confirmed is True

    # From now on a password-only login is not enough.
    fresh = APIClient()
    assert login(fresh, user).json() == {"otp_required": True}


def test_2fa_setup_requires_auth(client):
    assert client.post("/api/accounts/2fa/setup/").status_code == 403
    assert client.post("/api/accounts/2fa/verify/", {"token": "123456"}, format="json").status_code == 403


def test_2fa_verify_without_setup(client):
    login(client, make_user())
    assert client.post("/api/accounts/2fa/verify/", {"token": "123456"}, format="json").status_code == 400


def test_2fa_setup_again_replaces_pending_device(client):
    user = make_user()
    login(client, user)
    client.post("/api/accounts/2fa/setup/")
    client.post("/api/accounts/2fa/setup/")
    assert TOTPDevice.objects.filter(user=user).count() == 1


def test_2fa_setup_on_enrolled_account_needs_fresh_auth(client):
    user = make_user()
    device = make_device(user)
    login(client, user, otp_token=code_for(device))
    expire_fresh_auth(client)
    res = client.post("/api/accounts/2fa/setup/")
    assert res.status_code == 403
    assert res.json()["code"] == "reauth_required"


# ------------------------------------------------------------- step-up reauth


def expire_fresh_auth(client):
    session = client.session
    session[REAUTH_SESSION_KEY] = (timezone.now() - timedelta(minutes=6)).isoformat()
    session.save()


class _StepUpView(APIView):
    permission_classes = [IsAuthenticated, FreshAuthRequired]

    def post(self, request):
        return Response({"ok": True})


def _call_step_up(client, user):
    """Run _StepUpView with the test client's real session."""
    request = APIRequestFactory().post("/x/")
    request.session = client.session
    force_authenticate(request, user=user)
    return _StepUpView.as_view()(request)


def test_fresh_auth_allowed_right_after_login(client):
    user = make_user()
    login(client, user)
    assert _call_step_up(client, user).status_code == 200


def test_fresh_auth_denied_when_stale_then_restored_by_password(client):
    user = make_user()
    login(client, user)
    expire_fresh_auth(client)

    res = _call_step_up(client, user)
    assert res.status_code == 403
    assert res.data["code"] == "reauth_required"

    assert client.post("/api/accounts/reauth/", {"password": "wrong"}, format="json").status_code == 400
    assert _call_step_up(client, user).status_code == 403

    assert client.post("/api/accounts/reauth/", {"password": PASSWORD}, format="json").status_code == 204
    assert _call_step_up(client, user).status_code == 200


def test_reauth_with_otp(client):
    user = make_user()
    device = make_device(user)
    login(client, user, otp_token=code_for(device))
    expire_fresh_auth(client)
    # The login consumed the current time step; use the next one (within tolerance).
    res = client.post("/api/accounts/reauth/", {"otp_token": code_for(device, offset=1)}, format="json")
    assert res.status_code == 204
    assert _call_step_up(client, user).status_code == 200


def test_reauth_validation_and_auth(client):
    assert client.post("/api/accounts/reauth/", {"password": PASSWORD}, format="json").status_code == 403
    login(client, make_user())
    assert client.post("/api/accounts/reauth/", {}, format="json").status_code == 400


def test_fresh_auth_denied_without_marker():
    user = make_user()
    request = APIRequestFactory().post("/x/")
    request.session = {}
    force_authenticate(request, user=user)
    assert _StepUpView.as_view()(request).status_code == 403


def test_require_fresh_auth_decorator(client, rf):
    user = make_user()

    @require_fresh_auth
    def view(request):
        from django.http import HttpResponse

        return HttpResponse("ok")

    from django.contrib.auth.models import AnonymousUser

    request = rf.post("/x/")
    request.user, request.session = AnonymousUser(), {}
    assert view(request).status_code == 401

    request.user = user
    assert view(request).status_code == 403

    request.session = {REAUTH_SESSION_KEY: timezone.now().isoformat()}
    assert view(request).status_code == 200


# ---------------------------------------------------------------------- roles


class _AdminView(APIView):
    permission_classes = [IsAdmin]

    def get(self, request):
        return Response({"ok": True})

    def post(self, request):
        return Response({"ok": True})


class _AdminOrReadOnlyView(_AdminView):
    permission_classes = [IsAdminOrReadOnly]


@pytest.mark.parametrize(
    "view,role,method,expected",
    [
        (_AdminView, "admin", "get", 200),
        (_AdminView, "admin", "post", 200),
        (_AdminView, "viewer", "get", 403),
        (_AdminView, "viewer", "post", 403),
        (_AdminView, None, "get", 403),
        (_AdminOrReadOnlyView, "admin", "get", 200),
        (_AdminOrReadOnlyView, "admin", "post", 200),
        (_AdminOrReadOnlyView, "viewer", "get", 200),
        (_AdminOrReadOnlyView, "viewer", "post", 403),
        (_AdminOrReadOnlyView, None, "get", 403),
        (_AdminOrReadOnlyView, None, "post", 403),
    ],
)
def test_role_permissions(view, role, method, expected):
    request = getattr(APIRequestFactory(), method)("/x/")
    if role:
        force_authenticate(request, user=make_user(role=role))
    assert view.as_view()(request).status_code == expected
