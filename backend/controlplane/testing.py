"""Test-only helpers (enabled by BAKER_CUSTOM_CLASS in controlplane/test_settings.py).

Most tests predate workspaces and build users and servers with ``baker.make`` without
saying which workspace they belong to. ``WorkspaceBaker`` puts every such row into one
shared test workspace (the oldest one: "theangaarlabs", created by the data
migration), so those tests keep exercising a single-tenant world. A workspace-owned
row built with an explicit ``server``/``site`` inherits that server's workspace, the
way production code derives it.

This only changes how *test fixtures* are built; production code paths (sign-up,
"Add server", user creation, alert/audit/terminal writes) set the workspace themselves
and are tested for it without this help (see accounts/test_tenancy.py, which passes
``workspace=`` explicitly everywhere).
"""

from __future__ import annotations

from model_bakery.baker import Baker


def default_test_workspace():
    from accounts.models import Workspace

    workspace = Workspace.objects.order_by("created_at", "pk").first()
    return workspace or Workspace.objects.create(name="theangaarlabs")


def _has_workspace_field(model) -> bool:
    try:
        field = model._meta.get_field("workspace")
    except Exception:  # noqa: BLE001 - FieldDoesNotExist
        return False
    return field.is_relation and field.related_model._meta.label == "accounts.Workspace"


class WorkspaceBaker(Baker):
    def _make(self, *args, **attrs):
        if _has_workspace_field(self.model) and "workspace" not in attrs and "workspace_id" not in attrs:
            attrs["workspace"] = self._derived_workspace(attrs)
        return super()._make(*args, **attrs)

    @staticmethod
    def _derived_workspace(attrs):
        server = attrs.get("server")
        site = attrs.get("site")
        if server is None and site is not None and hasattr(site, "server"):
            server = site.server
        if server is not None and getattr(server, "workspace_id", None) is not None:
            return server.workspace
        return default_test_workspace()
