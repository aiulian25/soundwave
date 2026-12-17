from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('channel', '0005_original_download_quality')]

    # Old all-time totals cannot identify which files were in the last listing.
    operations = [
        migrations.AddField(
            model_name='channel',
            name='window_depth',
            field=models.PositiveIntegerField(editable=False, null=True),
        ),
        migrations.AddField(
            model_name='channel',
            name='window_total',
            field=models.PositiveIntegerField(editable=False, null=True),
        ),
        migrations.AddField(
            model_name='channel',
            name='window_available',
            field=models.PositiveIntegerField(editable=False, null=True),
        ),
        migrations.AddField(
            model_name='channel',
            name='refresh_token',
            field=models.UUIDField(editable=False, null=True),
        ),
    ]
