from django.db import migrations


class Migration(migrations.Migration):
    """Drops stored YouTube cookie text: nothing read it, and it was kept unencrypted."""

    dependencies = [
        ('user', '0016_account_pending_email_sent_at'),
    ]

    operations = [
        migrations.RemoveField(
            model_name='useryoutubeaccount',
            name='cookies_file',
        ),
    ]
