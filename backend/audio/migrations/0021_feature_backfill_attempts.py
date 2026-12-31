from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('audio', '0020_radio_progress')]

    operations = [
        migrations.AddField(
            model_name='audio',
            name='feature_backfill_attempts',
            field=models.PositiveSmallIntegerField(default=0, editable=False),
        ),
    ]
