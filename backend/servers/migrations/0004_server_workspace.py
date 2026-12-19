import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    """Step 1 of 3: nullable column. accounts.0004 fills it, 0005 makes it required."""

    dependencies = [
        ('accounts', '0003_workspace'),
        ('servers', '0003_servermetricsample'),
    ]

    operations = [
        migrations.AddField(
            model_name='server',
            name='workspace',
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.CASCADE, related_name='servers', to='accounts.workspace'),
        ),
    ]
