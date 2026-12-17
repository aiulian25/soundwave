from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError
from django.db.models.functions import Length


def check_before_narrowing(apps, schema_editor):
    history = apps.get_model('stats', 'ListeningHistory')
    if schema_editor.connection.vendor == 'postgresql':
        # Keep a new long play from slipping in between the check and ALTER.
        table = schema_editor.quote_name(history._meta.db_table)
        schema_editor.execute(f'LOCK TABLE {table} IN ACCESS EXCLUSIVE MODE')
    rows = history.objects.using(schema_editor.connection.alias)
    if rows.alias(artist_length=Length('artist')).filter(artist_length__gt=255).exists():
        raise IrreversibleError('Cannot narrow listening history while artists exceed 255 characters.')


class Migration(migrations.Migration):
    dependencies = [('stats', '0003_listening_event_identity')]

    operations = [
        migrations.AlterField(
            model_name='listeninghistory',
            name='artist',
            field=models.CharField(blank=True, max_length=500),
        ),
        migrations.RunPython(migrations.RunPython.noop, check_before_narrowing),
    ]
