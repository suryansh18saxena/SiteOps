import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    """Step 3 of 3: every server now has a workspace; names are unique per workspace."""

    dependencies = [
        ('accounts', '0004_default_workspace'),
        ('servers', '0004_server_workspace'),
    ]

    operations = [
        migrations.AlterField(
            model_name='server',
            name='workspace',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='servers', to='accounts.workspace'),
        ),
        migrations.AlterField(
            model_name='server',
            name='name',
            field=models.CharField(max_length=100),
        ),
        migrations.AddConstraint(
            model_name='server',
            constraint=models.UniqueConstraint(fields=('workspace', 'name'), name='unique_server_name_per_workspace'),
        ),
    ]
