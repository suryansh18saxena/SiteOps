import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0003_workspace'),
        ('terminal', '0003_terminalrecordingchunk'),
    ]

    operations = [
        migrations.AddField(
            model_name='terminalsession',
            name='workspace',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='terminal_sessions', to='accounts.workspace'),
        ),
    ]
