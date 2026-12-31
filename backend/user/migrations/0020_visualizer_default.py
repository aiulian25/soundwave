from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('user', '0019_login_timestamp')]
    operations = [
        migrations.AlterField(
            model_name='userconfig',
            name='visualizer_theme',
            field=models.CharField(default='radial-metallic', help_text='Audio visualizer theme', max_length=50),
        ),
    ]
