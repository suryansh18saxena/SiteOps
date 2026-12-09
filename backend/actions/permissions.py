"""Permission checks for the `actions` endpoints.

Per CONTRACTS.md, the admin-role check and step-up re-auth are owned by the
`accounts` app ("implement as a decorator/permission class in accounts,
reusable by actions and terminal"). The classes here are thin adapters that
delegate to `accounts.permissions`, so `actions` has one stable seam that:

  - keeps importing even if `accounts.permissions` is missing or renames a
    class while the features are being built in parallel, and
  - gives tests a single place to patch (`actions.permissions.IsAdmin` /
    `actions.permissions.StepUpVerified`).

Step-up fails CLOSED: if `accounts` exposes no step-up permission class, the
destructive endpoints are denied rather than silently left unprotected.
"""

from __future__ import annotations

import importlib

from rest_framework.permissions import BasePermission

# Names `accounts.permissions` may use for the step-up class. The first one is
# what accounts actually ships; the rest are tolerated aliases.
STEP_UP_CLASS_NAMES = ("FreshAuthRequired", "StepUpVerified", "StepUpRequired", "RecentReauthRequired")


def _accounts_permission(*names):
    """Return the first matching class from `accounts.permissions`, or None."""
    try:
        module = importlib.import_module("accounts.permissions")
    except ImportError:
        return None
    for name in names:
        cls = getattr(module, name, None)
        if cls is not None:
            return cls
    return None


class IsAdmin(BasePermission):
    """Require the authenticated user to have the admin role."""

    message = "Admin role required."
    code = "admin_required"

    def has_permission(self, request, view) -> bool:
        user = getattr(request, "user", None)
        if not (user and user.is_authenticated):
            return False
        delegate = _accounts_permission("IsAdmin")
        if delegate is not None:
            return bool(delegate().has_permission(request, view))
        return getattr(user, "role", None) == "admin"


class StepUpVerified(BasePermission):
    """Require recent step-up re-auth (password/OTP re-check) for the session.

    Delegates to `accounts.permissions.FreshAuthRequired`. A denial surfaces as
    `403 {"detail": ..., "code": "reauth_required"}`; the client should then
    call `POST /api/accounts/reauth/` and retry.
    """

    message = "Fresh re-authentication required."
    code = "reauth_required"

    def has_permission(self, request, view) -> bool:
        delegate = _accounts_permission(*STEP_UP_CLASS_NAMES)
        if delegate is None:
            return False  # fail closed
        return bool(delegate().has_permission(request, view))
