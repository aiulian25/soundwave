from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('playlist', '0006_smart_playlists_by_rating')]

    operations = [
        migrations.AddField(
            model_name='playlist',
            name='refresh_token',
            field=models.UUIDField(editable=False, null=True),
        ),
        migrations.AddField(
            model_name='playlist',
            name='listing_token',
            field=models.UUIDField(editable=False, null=True),
        ),
    ]
