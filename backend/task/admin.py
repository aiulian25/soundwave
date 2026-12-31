"""Task admin - tasks are managed through Celery"""

from django.apps import apps
from django.contrib import admin

SCHEDULE_EDITOR_APP = 'django_celery_beat'

# Schedules come from config/celery.py and the scheduler never reads these tables, so a record
# edited here would change nothing. The editor is hidden; the tables and their rows are kept.
for schedule_model in apps.get_app_config(SCHEDULE_EDITOR_APP).get_models():
    if admin.site.is_registered(schedule_model):
        admin.site.unregister(schedule_model)
