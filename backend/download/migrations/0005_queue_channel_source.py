from django.db import migrations, models
from django.db.models import Exists, F, OuterRef, Subquery, Value
from django.db.models.functions import Concat


def backfill_channel_sources(apps, schema_editor):
    """Only infer the old channel writer's signature. Leave uncertain work unassigned."""
    db = schema_editor.connection.alias
    queues = apps.get_model('download', 'DownloadQueue').objects.using(db)
    channels = apps.get_model('channel', 'Channel').objects.using(db)
    audio = apps.get_model('audio', 'Audio').objects.using(db)

    # Check for a second match BEFORE filtering on the subscription date. A
    # newer namesake still makes the label ambiguous.
    matches = channels.filter(owner_id=OuterRef('owner_id'), channel_name=OuterRef('channel_name')).order_by()
    source = matches.filter(created_date__lte=OuterRef('added_date')).exclude(channel_id='')
    # Restore and manual track requests also stored the label, but had an
    # Audio row (including a fileless placeholder) before they queued work.
    existing = audio.filter(owner_id=OuterRef('owner_id'), youtube_id=OuterRef('youtube_id'))
    queues.filter(
        Exists(source), ~Exists(matches[1:]), ~Exists(existing),
        source_channel_id__isnull=True, source_playlist_id='', auto_start=True,
        status__in=('pending', 'downloading', 'failed'),
        url=Concat(Value('https://www.youtube.com/watch?v='), F('youtube_id')),
    ).exclude(channel_name='').exclude(youtube_id='').update(
        source_channel_id=Subquery(source.values('channel_id')[:1]),
    )


class Migration(migrations.Migration):
    dependencies = [
        ('download', '0004_downloadqueue_reserved_bytes'),
        ('channel', '0005_original_download_quality'),
    ]

    operations = [
        migrations.AddField(
            model_name='downloadqueue',
            name='source_channel_id',
            field=models.CharField(
                max_length=50, null=True, blank=True, editable=False,
                help_text='Channel subscription that queued this row',
            ),
        ),
        migrations.AddIndex(
            model_name='downloadqueue',
            index=models.Index(fields=['owner', 'source_channel_id'], name='download_owner_channel_idx'),
        ),
        migrations.RunPython(backfill_channel_sources, migrations.RunPython.noop),
    ]
