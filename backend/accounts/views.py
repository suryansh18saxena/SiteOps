import logging
from base64 import b32encode

import django_otp
from django.contrib.auth import authenticate, login as auth_login, logout as auth_logout
from django_otp.plugins.otp_totp.models import TOTPDevice
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from django.contrib.auth import update_session_auth_hash
from django.db.models import ProtectedError
from django.shortcuts import get_object_or_404

from .models import User
from .permissions import FreshAuthRequired, IsAdmin, has_fresh_auth, mark_fresh_auth
from .serializers import (
    ChangePasswordSerializer,
    LoginSerializer,
    OTPVerifySerializer,
    ReauthSerializer,
    UserCreateSerializer,
    UserSerializer,
    UserUpdateSerializer,
)

logger = logging.getLogger(__name__)


def log_action(*args, **kwargs):
    """Call ``audit.services.log_action`` (owned by the `audit` app, see CONTRACTS.md).

    Imported lazily because features are built in parallel and `audit` may not
    be importable yet. An audit failure is logged but never turns a login or
    logout into a 500.
    """
    try:
        from audit.services import log_action as _log_action
    except ImportError:
        return None
    try:
        return _log_action(*args, **kwargs)
    except Exception:  # noqa: BLE001
        logger.exception("audit.services.log_action failed")
        return None


def _qr_svg(text: str) -> str:
    """The provisioning URI as an inline SVG QR code ("" if it can't be rendered)."""
    try:
        import io

        import qrcode
        import qrcode.image.svg

        image = qrcode.make(text, image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=2)
        buffer = io.BytesIO()
        image.save(buffer)
        return buffer.getvalue().decode("utf-8")
    except Exception:  # noqa: BLE001 - the secret can still be typed in by hand
        logger.exception("could not render 2FA QR code")
        return ""


class LoginView(APIView):
    """POST {username, password, otp_token?}.

    If the user has no confirmed OTP device, logs in immediately. If they
    do, the first call (without otp_token, or with a wrong one) responds
    with {"otp_required": true} instead of logging in; the frontend then
    collects a TOTP code and resubmits username+password+otp_token together.
    """

    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    def post(self, request):
        serializer = LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        username = serializer.validated_data["username"]
        password = serializer.validated_data["password"]
        otp_token = serializer.validated_data.get("otp_token") or ""

        # Pass the underlying HttpRequest: django-axes annotates/reads it.
        user = authenticate(request._request, username=username, password=password)
        if user is None:
            log_action(actor=None, action="login_failed", result="failure", detail=f"username={username}")
            return Response({"detail": "Invalid username or password."}, status=status.HTTP_400_BAD_REQUEST)

        devices = list(django_otp.devices_for_user(user, confirmed=True))
        if devices:
            if not otp_token:
                return Response({"otp_required": True}, status=status.HTTP_200_OK)

            matched = django_otp.match_token(user, otp_token)
            if matched is None:
                log_action(actor=user, action="login_failed", result="failure", detail="invalid 2fa code")
                return Response(
                    {"otp_required": True, "detail": "Invalid 2FA code."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            auth_login(request, user)
            django_otp.login(request, matched)
        else:
            auth_login(request, user)

        mark_fresh_auth(request)
        log_action(actor=user, action="login", result="success")
        return Response(UserSerializer(user).data, status=status.HTTP_200_OK)


class LogoutView(APIView):
    def post(self, request):
        user = request.user
        auth_logout(request)
        log_action(actor=user, action="logout", result="success")
        return Response(status=status.HTTP_204_NO_CONTENT)


class MeView(APIView):
    def get(self, request):
        return Response(UserSerializer(request.user).data)


class TwoFactorSetupView(APIView):
    """POST with no body. Creates a fresh, unconfirmed TOTP device for the
    current user and returns its provisioning URI + raw secret so the
    frontend can render a QR code (otpauth_url) or let the user type the
    secret in manually. The device is not usable for login until confirmed
    via /2fa/verify/.
    """

    def post(self, request):
        # Adding a device to an account that already has 2FA is sensitive:
        # a hijacked stale session must not be able to enrol its own device.
        already_enrolled = TOTPDevice.objects.filter(user=request.user, confirmed=True).exists()
        if already_enrolled and not has_fresh_auth(request.session):
            return Response(FreshAuthRequired.message, status=status.HTTP_403_FORBIDDEN)
        TOTPDevice.objects.filter(user=request.user, confirmed=False).delete()
        device = TOTPDevice.objects.create(user=request.user, name="default", confirmed=False)
        return Response(
            {
                "otpauth_url": device.config_url,
                "secret": b32encode(device.bin_key).decode("ascii"),
                "qr_svg": _qr_svg(device.config_url),
            },
            status=status.HTTP_201_CREATED,
        )


class TwoFactorVerifyView(APIView):
    """POST {token}. Confirms the most recently created unconfirmed device
    for the current user, enabling 2FA on this account."""

    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    def post(self, request):
        serializer = OTPVerifySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        token = serializer.validated_data["token"]

        device = (
            TOTPDevice.objects.filter(user=request.user, confirmed=False).order_by("-id").first()
        )
        if device is None:
            return Response(
                {"detail": "No pending 2FA setup. Call /2fa/setup/ first."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not device.verify_token(token):
            return Response({"detail": "Invalid code."}, status=status.HTTP_400_BAD_REQUEST)

        device.confirmed = True
        device.save(update_fields=["confirmed"])
        django_otp.login(request, device)
        mark_fresh_auth(request)
        log_action(actor=request.user, action="2fa_enabled", result="success")
        return Response({"confirmed": True}, status=status.HTTP_200_OK)


class ReauthView(APIView):
    """POST {password} or {otp_token}. Refreshes the "fresh auth" window
    (see accounts.permissions.FreshAuthRequired) without a full re-login.
    Intended for the step-up prompt other features will show before a
    destructive action or opening a terminal.

    Throttled: a stolen session cookie must not allow unlimited password guessing.
    """

    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    def post(self, request):
        serializer = ReauthSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        password = serializer.validated_data.get("password") or ""
        otp_token = serializer.validated_data.get("otp_token") or ""

        verified = False
        if password and request.user.check_password(password):
            verified = True
        elif otp_token:
            verified = django_otp.match_token(request.user, otp_token) is not None

        if not verified:
            log_action(actor=request.user, action="reauth_failed", result="failure")
            return Response({"detail": "Re-authentication failed."}, status=status.HTTP_400_BAD_REQUEST)

        mark_fresh_auth(request)
        log_action(actor=request.user, action="reauth", result="success")
        return Response(status=status.HTTP_204_NO_CONTENT)


class TwoFactorDisableView(APIView):
    """POST. Removes every TOTP device of the current user (fresh re-auth required)."""

    permission_classes = [IsAuthenticated, FreshAuthRequired]

    def post(self, request):
        deleted, _ = TOTPDevice.objects.filter(user=request.user).delete()
        if deleted:
            log_action(actor=request.user, action="2fa_disabled", result="success")
        return Response({"two_factor_enabled": False})


class ChangePasswordView(APIView):
    """POST {current_password, new_password}. Keeps this session, ends the user's others."""

    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    def post(self, request):
        serializer = ChangePasswordSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        user = request.user
        if not user.check_password(serializer.validated_data["current_password"]):
            log_action(actor=user, action="password_change", result="failure", detail="wrong current password")
            return Response(
                {"current_password": ["That password is not correct."]}, status=status.HTTP_400_BAD_REQUEST
            )
        user.set_password(serializer.validated_data["new_password"])
        user.save(update_fields=["password"])
        # Changing the password invalidates every session of this user; keep this one.
        update_session_auth_hash(request, user)
        mark_fresh_auth(request)
        log_action(actor=user, action="password_change", result="success")
        return Response(status=status.HTTP_204_NO_CONTENT)


class UserListCreateView(APIView):
    """GET: every account (admins). POST: create one (admin + fresh re-auth)."""

    def get_permissions(self):
        if self.request.method == "POST":
            return [IsAdmin(), FreshAuthRequired()]
        return [IsAdmin()]

    def get(self, request):
        return Response(UserSerializer(User.objects.order_by("username"), many=True).data)

    def post(self, request):
        serializer = UserCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        log_action(actor=request.user, action="user_create", detail=f"{user.username} ({user.role})")
        return Response(UserSerializer(user).data, status=status.HTTP_201_CREATED)


class UserDetailView(APIView):
    """PATCH / DELETE one account (admin + fresh re-auth).

    An admin cannot demote, deactivate or delete their own account, so there is always
    at least one working admin.
    """

    permission_classes = [IsAdmin, FreshAuthRequired]

    def patch(self, request, user_id):
        target = get_object_or_404(User, pk=user_id)
        serializer = UserUpdateSerializer(data=request.data, context={"target": target})
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        is_self = target.pk == request.user.pk
        if is_self and (data.get("role", target.role) != User.Role.ADMIN or data.get("is_active") is False):
            return Response(
                {"detail": "You can't demote or deactivate your own account."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        changes = []
        for field in ("email", "role", "is_active"):
            if field in data and getattr(target, field) != data[field]:
                setattr(target, field, data[field])
                changes.append(f"{field}={data[field]}")
        if "password" in data:
            target.set_password(data["password"])
            changes.append("password reset")
        target.save()
        if "password" in data and is_self:
            update_session_auth_hash(request, target)
        if data.get("reset_two_factor"):
            TOTPDevice.objects.filter(user=target).delete()
            changes.append("2fa reset")
        if changes:
            log_action(actor=request.user, action="user_update", detail=f"{target.username}: {', '.join(changes)}")
        return Response(UserSerializer(target).data)

    def delete(self, request, user_id):
        target = get_object_or_404(User, pk=user_id)
        if target.pk == request.user.pk:
            return Response({"detail": "You can't delete your own account."}, status=status.HTTP_400_BAD_REQUEST)
        username = target.username
        try:
            target.delete()
        except ProtectedError:
            # Terminal recordings are an audit trail and keep their author.
            return Response(
                {"detail": "This user has recorded terminal sessions and can't be deleted. Deactivate them instead."},
                status=status.HTTP_409_CONFLICT,
            )
        log_action(actor=request.user, action="user_delete", detail=username)
        return Response(status=status.HTTP_204_NO_CONTENT)
