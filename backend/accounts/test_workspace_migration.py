"""The multi-tenancy migrations move an existing single-tenant install into one workspace."""

import uuid

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from accounts.models import Workspace

BEFORE = [
    ("accounts", "0002_alter_user_managers"),
    ("servers", "0003_servermetricsample"),
    ("alerts", "0002_alert_acknowledged_at_alert_acknowledged_by_and_more"),
    ("audit", "0001_initial"),
    ("terminal", "0003_terminalrecordingchunk"),
]


def test_fresh_database_has_the_default_workspace(db):
    # The test database was built by running every migration on an empty database.
    assert Workspace.objects.filter(name="theangaarlabs").exists()


@pytest.mark.django_db(transaction=True)
def test_existing_data_moves_into_theangaarlabs():
    executor = MigrationExecutor(connection)
    latest = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate(BEFORE)
        old = MigrationExecutor(connection).loader.project_state(BEFORE).apps
        User = old.get_model("accounts", "User")
        Server = old.get_model("servers", "Server")
        Alert = old.get_model("alerts", "Alert")
        Audit = old.get_model("audit", "AuditLogEntry")
        Session = old.get_model("terminal", "TerminalSession")

        alice = User.objects.create(username="alice", role="admin")
        bob = User.objects.create(username="bob", role="viewer")
        web = Server.objects.create(id=uuid.uuid4(), name="web-1", created_by=alice)
        db = Server.objects.create(id=uuid.uuid4(), name="db-1")
        Alert.objects.create(kind="server_stale", key=str(web.id), server=web, title="t")
        Audit.objects.create(actor=alice, actor_username="alice", action="login")
        Audit.objects.create(action="login_failed", detail="username=nobody")  # no owner
        Session.objects.create(server=web, server_name="web-1", opened_by=alice, session_id="s1")
        Session.objects.create(server=None, server_name="gone", opened_by=bob, session_id="s2")

        executor = MigrationExecutor(connection)
        executor.migrate(latest)
        new = executor.loader.project_state(latest).apps

        workspace = new.get_model("accounts", "Workspace").objects.get(name="theangaarlabs")
        for app_label, model_name, count in (
            ("accounts", "User", 2),
            ("servers", "Server", 2),
            ("alerts", "Alert", 1),
            ("audit", "AuditLogEntry", 2),
            ("terminal", "TerminalSession", 2),
        ):
            rows = new.get_model(app_label, model_name).objects.all()
            assert rows.count() == count, model_name
            assert set(rows.values_list("workspace_id", flat=True)) == {workspace.pk}, model_name
        assert {db.name, web.name} == set(new.get_model("servers", "Server").objects.values_list("name", flat=True))
        assert new.get_model("accounts", "Workspace").objects.count() == 1
    finally:
        MigrationExecutor(connection).migrate(latest)
