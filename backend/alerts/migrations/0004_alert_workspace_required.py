import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    """Step 3 of 3: every alert now has a workspace; open alerts are unique per workspace."""

    dependencies = [
        ('accounts', '0004_default_workspace'),
        ('alerts', '0003_alert_workspace'),
    ]

    operations = [
        migrations.AlterField(
            model_name='alert',
            name='workspace',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='alerts', to='accounts.workspace'),
        ),
        migrations.RemoveConstraint(
            model_name='alert',
            name='unique_open_alert_per_kind_key',
        ),
        migrations.AddConstraint(
            model_name='alert',
            constraint=models.UniqueConstraint(condition=models.Q(('resolved_at__isnull', True)), fields=('workspace', 'kind', 'key'), name='unique_open_alert_per_workspace_kind_key'),
        ),
    ]
