"""
Role and step-up re-auth permissions, shared by every feature.

Role permissions
-----------------
``IsAdmin`` / ``IsAdminOrReadOnly`` check ``request.user.role`` (see
``accounts.models.User``). Use them like any other DRF permission class::

    from accounts.permissions import IsAdmin

    class ServerAdminView(APIView):
        permission_classes = [IsAdmin]

Step-up re-auth
---------------
``FreshAuthRequired`` is a reusable DRF permission class for "step-up"
protected endpoints — destructive actions (restart/rollback/etc, owned by the
`actions` app) and opening a raw terminal session (owned by the `terminal`
app). It does NOT replace ``IsAuthenticated``; combine them:

    from rest_framework.permissions import IsAuthenticated
    from accounts.permissions import FreshAuthRequired

    class RestartContainerView(APIView):
        permission_classes = [IsAuthenticated, FreshAuthRequired]

A request is allowed only if the user authenticated (password login, or
completed a 2FA login) within the last ``FRESH_AUTH_WINDOW`` (default 5
minutes), tracked via ``request.session[REAUTH_SESSION_KEY]``. When the
check fails, DRF returns ``403 {"detail": "Fresh re-authentication
required.", "code": "reauth_required"}`` — the frontend should catch that
`code` and prompt the user to re-enter their password or OTP code, then call
``POST /api/accounts/reauth/`` (body: ``{"password": "..."}`` or
``{"otp_token": "..."}``) before retrying the original request.

Outside of DRF views (e.g. a Channels consumer in `terminal`), call
``has_fresh_auth(scope["session"])`` directly with the ASGI session.

For plain Django function views there is also a decorator::

    from accounts.permissions import require_fresh_auth

    @require_fresh_auth
    def my_view(request): ...

It returns 401 if not logged in and the same 403 JSON body otherwise.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from functools import wraps

from urllib.parse import urlparse

from django.conf import settings
from django.http import JsonResponse

from django.utils import timezone
from rest_framework.permissions import SAFE_METHODS, BasePermission

FRESH_AUTH_WINDOW = timedelta(minutes=5)
REAUTH_SESSION_KEY = "reauth_at"


def mark_fresh_auth(request) -> None:
    """Record "now" as the last time this session proved who the user is.

    Call this after a successful password login and after a successful OTP
    verification (login-time or step-up re-auth).
    """
    request.session[REAUTH_SESSION_KEY] = timezone.now().isoformat()


def has_fresh_auth(session) -> bool:
    """Return True if the given session re-authenticated within the window."""
    raw = session.get(REAUTH_SESSION_KEY)
    if not raw:
        return False
    try:
        last = datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        return False
    if timezone.is_naive(last):
        last = timezone.make_aware(last, timezone.get_default_timezone())
    return timezone.now() - last <= FRESH_AUTH_WINDOW


class FreshAuthRequired(BasePermission):
    """Require the session to have proven identity within the last 5 minutes."""

    # A dict message becomes the 403 response body verbatim, so the frontend
    # can branch on ``code``.
    message = {"detail": "Fresh re-authentication required.", "code": "reauth_required"}

    def has_permission(self, request, view) -> bool:
        user = request.user
        if not (user and user.is_authenticated):
            return False
        return has_fresh_auth(request.session)


class IsAdmin(BasePermission):
    """Allow only users with role == admin."""

    message = "Admin role required."

    def has_permission(self, request, view) -> bool:
        user = request.user
        return bool(user and user.is_authenticated and user.role == user.Role.ADMIN)


class IsAdminOrReadOnly(BasePermission):
    """Any authenticated user may read (safe methods); only admins may write."""

    message = "Admin role required for this action."

    def has_permission(self, request, view) -> bool:
        user = request.user
        if not (user and user.is_authenticated):
            return False
        if request.method in SAFE_METHODS:
            return True
        return user.role == user.Role.ADMIN


def require_fresh_auth(view_func):
    """Decorator form of ``FreshAuthRequired`` for plain (sync) Django views."""

    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return JsonResponse({"detail": "Authentication required."}, status=401)
        if not has_fresh_auth(request.session):
            return JsonResponse(FreshAuthRequired.message, status=403)
        return view_func(request, *args, **kwargs)

    return wrapper


def origin_allowed(scope) -> bool:
    """Block cross-site WebSocket hijacking: a browser's Origin must be one we trust.

    Browsers attach the session cookie to a WebSocket handshake started by any page,
    so every browser-facing consumer must call this before accepting. Non-browser
    clients send no Origin header and are let through (they still need a session).
    """
    headers = dict(scope.get("headers") or [])
    origin = headers.get(b"origin", b"").decode("latin1")
    if not origin:
        return True
    trusted = set(getattr(settings, "CORS_ALLOWED_ORIGINS", [])) | set(
        getattr(settings, "CSRF_TRUSTED_ORIGINS", [])
    )
    if origin in trusted:
        return True
    host = headers.get(b"host", b"").decode("latin1")
    return bool(host) and urlparse(origin).netloc == host
