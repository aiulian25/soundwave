from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('playlist', '0007_playlist_refresh_tokens')]

    operations = [
        migrations.AddField(
            model_name='playlistitem',
            name='file_available',
            field=models.BooleanField(editable=False, null=True),
        ),
        migrations.AddIndex(
            model_name='playlistitem',
            index=models.Index(
                fields=['playlist'], condition=models.Q(file_available__isnull=True),
                name='playlist_unverified_members',
            ),
        ),
    ]
