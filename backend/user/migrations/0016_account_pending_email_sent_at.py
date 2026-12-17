from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('user', '0015_original_download_quality'),
    ]

    operations = [
        migrations.AddField(
            model_name='account',
            name='pending_email_sent_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
