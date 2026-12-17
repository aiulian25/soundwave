from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('audio', '0018_local_cover_sizes'),
    ]

    operations = [
        migrations.AddField(
            model_name='audioprogress',
            name='writer_id',
            field=models.UUIDField(editable=False, null=True),
        ),
        migrations.AddField(
            model_name='audioprogress',
            name='play_number',
            field=models.PositiveIntegerField(editable=False, null=True),
        ),
        migrations.AddField(
            model_name='audioprogress',
            name='sequence',
            field=models.PositiveIntegerField(editable=False, null=True),
        ),
    ]
