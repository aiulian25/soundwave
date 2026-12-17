from itertools import islice

from django.db import migrations, models
from django.db.models.functions import TruncDate


def rebuild_daily_totals(apps, schema_editor):
    """Replace only the derived daily rows, including dates with no surviving plays."""
    alias = schema_editor.connection.alias
    history = apps.get_model('stats', 'ListeningHistory').objects.using(alias)
    daily = apps.get_model('stats', 'ListeningStreak').objects.using(alias)
    totals = history.order_by().values('user_id', date=TruncDate('listened_at')).annotate(
        tracks_played=models.Count('pk'),
        duration_listened=models.Sum('duration_listened'),
    )

    # The preceding schema changes hold both tables through this atomic migration.
    # Rebuild in batches without loading every account's history into memory.
    daily.all().delete()
    rows = totals.iterator(chunk_size=500)
    while batch := list(islice(rows, 500)):
        daily.bulk_create([daily.model(**row) for row in batch])


class Migration(migrations.Migration):
    dependencies = [('stats', '0004_widen_artist_snapshot')]

    operations = [
        migrations.AddField(
            model_name='listeninghistory',
            name='achievements_pending',
            field=models.BooleanField(default=False, db_default=False, editable=False),
        ),
        migrations.AlterField(
            model_name='listeningstreak',
            name='duration_listened',
            field=models.BigIntegerField(default=0, help_text='Total seconds listened that day'),
        ),
        migrations.RunPython(rebuild_daily_totals, migrations.RunPython.noop),
    ]
