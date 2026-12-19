from rest_framework.authentication import SessionAuthentication


def has_api_access(user) -> bool:
    """A user may use the API only as a member of a workspace (or as a Django superuser,
    who then sees an empty workspace-scoped world unless attached to one)."""
    return bool(user and user.is_active and (user.workspace_id is not None or user.is_superuser))


class WorkspaceSessionAuthentication(SessionAuthentication):
    """Session auth (with DRF's CSRF check) that treats a non-superuser who belongs to
    no workspace as not logged in, so every protected endpoint answers 403.

    This is the project-wide default (REST_FRAMEWORK.DEFAULT_AUTHENTICATION_CLASSES), so
    a new view can't forget it. Data scoping itself is ``accounts.tenancy``.
    """

    def authenticate(self, request):
        result = super().authenticate(request)
        if result is None:
            return None
        user, auth = result
        if not has_api_access(user):
            return None
        return user, auth
