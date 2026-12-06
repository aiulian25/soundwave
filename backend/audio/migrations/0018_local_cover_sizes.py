from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('audio', '0017_audio_rating'),
    ]

    operations = [
        migrations.AddField(
            model_name='localaudio',
            name='cover_art_size',
            field=models.BigIntegerField(default=0, help_text='Cover art size in bytes'),
        ),
        migrations.AddField(
            model_name='localaudioplaylist',
            name='cover_image_size',
            field=models.BigIntegerField(default=0, help_text='Cover image size in bytes'),
        ),
    ]
