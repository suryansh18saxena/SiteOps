"""Move the single shared userbase into one workspace.

Creates the "theangaarlabs" workspace (also on an empty database, so a fresh install
has a workspace for `createsuperuser` to join) and assigns to it every existing user,
server, alert, audit entry and terminal session that has no workspace yet. Before
this migration there was exactly one tenant, so everything belongs to it, including
audit entries with no actor (failed logins, system events) and terminal sessions
whose server was removed.
"""

from django.db import migrations

DEFAULT_WORKSPACE_NAME = "theangaarlabs"


def forwards(apps, schema_editor):
    Workspace = apps.get_model("accounts", "Workspace")
    workspace = Workspace.objects.filter(name=DEFAULT_WORKSPACE_NAME).order_by("pk").first()
    if workspace is None:
        workspace = Workspace.objects.create(name=DEFAULT_WORKSPACE_NAME)

    # Historical models use plain managers, so the audit log's append-only queryset
    # guard doesn't apply here (adding the tenant column is a one-off backfill).
    for app_label, model_name in (
        ("accounts", "User"),
        ("servers", "Server"),
        ("alerts", "Alert"),
        ("audit", "AuditLogEntry"),
        ("terminal", "TerminalSession"),
    ):
        model = apps.get_model(app_label, model_name)
        model.objects.filter(workspace__isnull=True).update(workspace=workspace)


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0003_workspace'),
        ('servers', '0004_server_workspace'),
        ('alerts', '0003_alert_workspace'),
        ('audit', '0002_auditlogentry_workspace'),
        ('terminal', '0004_terminalsession_workspace'),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
