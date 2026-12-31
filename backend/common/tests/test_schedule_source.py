"""Periodic jobs come from the schedule in code; the database schedule editor is not offered."""

from celery.beat import PersistentScheduler
from celery.utils.imports import symbol_by_name
from django.apps import apps
from django.contrib import admin
from django.test import TestCase
from django_celery_beat.models import IntervalSchedule, PeriodicTask

from config.celery import app

SCHEDULE_EDITOR_APP = 'django_celery_beat'
DATABASE_SCHEDULER = 'DatabaseScheduler'


class ScheduleSourceTests(TestCase):
    def test_the_scheduler_reads_the_schedule_from_code(self):
        self.assertIs(symbol_by_name(app.conf.beat_scheduler), PersistentScheduler)
        self.assertNotIn(DATABASE_SCHEDULER, str(app.conf.beat_scheduler))
        self.assertGreater(len(app.conf.beat_schedule), 0)

    def test_every_scheduled_job_is_a_registered_task_and_is_scheduled_once(self):
        app.loader.import_default_modules()
        jobs = [(entry['task'], repr(entry['schedule'])) for entry in app.conf.beat_schedule.values()]

        self.assertEqual(len(jobs), len(set(jobs)))
        for task_name, _when in jobs:
            self.assertIn(task_name, app.tasks)

    def test_the_admin_site_offers_no_schedule_editor(self):
        editor_models = list(apps.get_app_config(SCHEDULE_EDITOR_APP).get_models())

        self.assertGreater(len(editor_models), 0)
        for model in editor_models:
            with self.subTest(model=model.__name__):
                self.assertFalse(admin.site.is_registered(model))

    def test_existing_schedule_records_are_kept_and_change_nothing(self):
        every_minute = IntervalSchedule.objects.create(every=1, period=IntervalSchedule.MINUTES)
        record = PeriodicTask.objects.create(name='left by an operator', task='task.tasks.not_a_task', interval=every_minute)

        self.assertTrue(PeriodicTask.objects.filter(pk=record.pk).exists())
        self.assertNotIn(record.task, {entry['task'] for entry in app.conf.beat_schedule.values()})
