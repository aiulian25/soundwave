from itertools import islice

from django.db import migrations, models


def initialize_progress(apps, schema_editor):
    # Replays and evictions cannot be reconstructed. Preserve the totals that
    # existing sessions reported immediately before the upgrade.
    sessions = apps.get_model('audio', 'RadioSession').objects.using(schema_editor.connection.alias)
    rows = sessions.only('played_youtube_ids', 'skipped_youtube_ids').order_by('pk').iterator(chunk_size=200)
    while batch := list(islice(rows, 200)):
        for session in batch:
            session.selection_count = len(session.played_youtube_ids)
            session.skip_count = len(session.skipped_youtube_ids)
        sessions.bulk_update(batch, ['selection_count', 'skip_count'])


class Migration(migrations.Migration):
    dependencies = [('audio', '0019_progress_order')]

    operations = [
        migrations.AddField(
            model_name='radiosession',
            name='selection_count',
            field=models.PositiveBigIntegerField(default=0, db_default=0, editable=False),
        ),
        migrations.AddField(
            model_name='radiosession',
            name='skip_count',
            field=models.PositiveBigIntegerField(default=0, db_default=0, editable=False),
        ),
        migrations.RunPython(initialize_progress, migrations.RunPython.noop),
    ]
