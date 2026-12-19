import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    """Step 1 of 3: nullable column. accounts.0004 fills it, 0004 makes it required."""

    dependencies = [
        ('accounts', '0003_workspace'),
        ('alerts', '0002_alert_acknowledged_at_alert_acknowledged_by_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='alert',
            name='workspace',
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.CASCADE, related_name='alerts', to='accounts.workspace'),
        ),
    ]
