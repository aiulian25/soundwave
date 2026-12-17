"""SW-020: liveness says the web process answers; readiness says the system works.

Run: python manage.py test common.tests.test_readiness --settings=config.settings_test
"""
import time
from io import StringIO
from unittest import mock

from celery.exceptions import TimeoutError as CeleryTimeout
from django.core.cache import cache
from django.core.management import call_command
from django.db import OperationalError
from django.test import TestCase, override_settings
from kombu.exceptions import OperationalError as BrokerError
from redis import ConnectionError as RedisConnectionError
from rest_framework.test import APIClient

from common.readiness import (
    HEARTBEAT_KEY,
    HEARTBEAT_STALE_SECONDS,
    readiness_report,
    record_heartbeat,
)
from common.tasks import heartbeat
from user.models import Account

MEMORY = {'used_memory': 10, 'maxmemory': 100}
GENERAL = {'alpha@x': [{'name': 'celery'}]}
DOWNLOADS = {'beta@x': [{'name': 'downloads'}]}
BOTH_WORKERS = [GENERAL, DOWNLOADS]
DUPLICATE_GENERAL = [GENERAL, {'downloads@x': [{'name': 'celery'}]}]
QUEUE_LENGTHS = {'celery': 3, 'downloads': 5}


class ReadinessTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        redis_patch = mock.patch('common.readiness.Redis.from_url')
        self.redis = redis_patch.start().return_value
        self.addCleanup(redis_patch.stop)
        self.redis.info.return_value = MEMORY
        self.redis.llen.side_effect = QUEUE_LENGTHS.get
        # Keep Celery's real inspection and reply handling, replacing only the broker exchange.
        broadcast = mock.patch('config.celery.app.control.broadcast', return_value=BOTH_WORKERS)
        self.broadcast = broadcast.start()
        self.addCleanup(broadcast.stop)
        record_heartbeat()


class ReportTests(ReadinessTestCase):
    def test_all_working(self):
        report = readiness_report()

        self.assertTrue(report['ready'])
        self.assertEqual(report['checks']['redis']['queued_tasks'], 3)
        self.assertEqual(report['checks']['redis']['queued_downloads'], 5)
        self.assertEqual(report['checks']['worker']['workers'], 2)

    def test_one_bounded_inspection_checks_all_replies(self):
        self.broadcast.return_value = [*DUPLICATE_GENERAL, DOWNLOADS]

        report = readiness_report()

        self.assertTrue(report['ready'])
        self.assertEqual(report['checks']['worker']['workers'], 3)
        self.broadcast.assert_called_once()
        self.assertEqual(self.broadcast.call_args.args[0], 'active_queues')
        options = self.broadcast.call_args.kwargs
        self.assertTrue(options['reply'])
        self.assertGreater(options['timeout'], 0)
        self.assertLessEqual(options['timeout'], 1)
        self.assertIsNone(options.get('limit'))

    def test_inspection_bounds_broker_setup_before_waiting_for_replies(self):
        readiness_report()

        connection = self.broadcast.call_args.kwargs.get('connection')
        self.assertIsNotNone(connection)
        options = connection.transport_options
        self.assertEqual(options['max_retries'], 0)
        for timeout in (connection.connect_timeout, options['socket_connect_timeout'], options['socket_timeout']):
            self.assertGreater(timeout, 0)
            self.assertLessEqual(timeout, 2)

    def test_each_queue_needs_a_consumer_regardless_of_worker_names_or_count(self):
        for replies, missing in [
            ([GENERAL], 'downloads'),
            ([DOWNLOADS], 'celery'),
            (DUPLICATE_GENERAL, 'downloads'),
            ([DOWNLOADS, {'general@x': [{'name': 'downloads'}]}], 'celery'),
            ([GENERAL, {'other@x': [{'name': 'unrelated'}]}], 'downloads'),
        ]:
            with self.subTest(replies=replies):
                self.broadcast.return_value = replies
                report = readiness_report()
                self.assertFalse(report['ready'])
                worker = report['checks']['worker']
                self.assertFalse(worker['ok'])
                self.assertEqual(worker['workers'], len(replies))
                self.assertIn(missing, worker['detail'])

    def test_downloads_must_not_share_a_worker_with_the_general_queue(self):
        shared = {'shared@x': [{'name': 'celery'}, {'name': 'downloads'}]}
        for replies in [[shared], [GENERAL, shared], [*BOTH_WORKERS, shared]]:
            with self.subTest(replies=replies):
                self.broadcast.return_value = replies
                self.assertFalse(readiness_report()['checks']['worker']['ok'])

    def test_empty_or_failed_queue_reports_do_not_count_as_consumers(self):
        for reply in ([], None, {'error': 'failed'}, [None, {}, {'name': []}]):
            with self.subTest(reply=reply):
                self.broadcast.return_value = [GENERAL, {'downloads@x': reply}]
                self.assertFalse(readiness_report()['ready'])

    def test_a_silent_worker_is_not_ready(self):
        self.broadcast.return_value = []

        report = readiness_report()

        self.assertFalse(report['ready'])
        self.assertFalse(report['checks']['worker']['ok'])
        self.assertEqual(report['checks']['worker']['workers'], 0)
        self.assertTrue(report['checks']['database']['ok'])

    def test_broker_failure_is_reported_not_raised(self):
        for error in (BrokerError, TimeoutError, CeleryTimeout, RedisConnectionError):
            with self.subTest(error=error):
                self.broadcast.side_effect = error('down')
                report = readiness_report()
                self.assertFalse(report['ready'])
                self.assertEqual(report['checks']['worker'], {'ok': False, 'detail': error.__name__})
                for name in ('database', 'redis', 'scheduler', 'email_verification'):
                    self.assertTrue(report['checks'][name]['ok'])

    def test_redis_down_is_reported_not_raised(self):
        self.redis.info.side_effect = RedisConnectionError('down')

        report = readiness_report()

        self.assertFalse(report['ready'])
        self.assertEqual(report['checks']['redis']['detail'], 'ConnectionError')
        self.redis.close.assert_called_once()

    def test_redis_timeouts_are_bounded(self):
        with mock.patch('common.readiness.Redis.from_url') as from_url:
            from_url.return_value.info.return_value = MEMORY
            from_url.return_value.llen.return_value = 0
            readiness_report()

        self.assertIn('socket_timeout', from_url.call_args.kwargs)
        self.assertIn('socket_connect_timeout', from_url.call_args.kwargs)

    def test_database_down_is_reported_not_raised(self):
        with mock.patch('common.readiness.connection.cursor', side_effect=OperationalError('down')):
            report = readiness_report()

        self.assertFalse(report['ready'])
        self.assertFalse(report['checks']['database']['ok'])

    def test_a_stale_heartbeat_means_the_scheduler_stopped(self):
        cache.set(HEARTBEAT_KEY, time.time() - HEARTBEAT_STALE_SECONDS - 5)

        report = readiness_report()

        self.assertFalse(report['ready'])
        self.assertFalse(report['checks']['scheduler']['ok'])
        self.assertTrue(report['checks']['worker']['ok'])

    def test_a_recent_heartbeat_within_the_margin_is_fine(self):
        cache.set(HEARTBEAT_KEY, time.time() - HEARTBEAT_STALE_SECONDS + 30)

        self.assertTrue(readiness_report()['checks']['scheduler']['ok'])

    def test_no_heartbeat_yet_is_not_ready(self):
        cache.delete(HEARTBEAT_KEY)

        self.assertFalse(readiness_report()['checks']['scheduler']['ok'])

    def test_redis_pressure_is_visible(self):
        self.assertFalse(readiness_report()['checks']['redis']['under_pressure'])

        self.redis.info.return_value = {'used_memory': 90, 'maxmemory': 100}

        self.assertTrue(readiness_report()['checks']['redis']['under_pressure'])

    def test_no_memory_limit_is_not_pressure(self):
        self.redis.info.return_value = {'used_memory': 90, 'maxmemory': 0}

        self.assertFalse(readiness_report()['checks']['redis']['under_pressure'])

    def test_the_heartbeat_task_records_the_time(self):
        cache.delete(HEARTBEAT_KEY)

        heartbeat()

        self.assertIsNotNone(cache.get(HEARTBEAT_KEY))

    def test_downloads_have_their_own_queue_and_nothing_else_shares_it(self):
        """A download can run for hours; it must not hold up the heartbeat or anything else (SW-113)."""
        from config.celery import DOWNLOAD_QUEUE_NAME, app

        def queue_of(task_name):
            return app.amqp.router.route({}, task_name)['queue'].name

        self.assertEqual(queue_of('task.tasks.download_audio_task'), DOWNLOAD_QUEUE_NAME)
        elsewhere = sorted(
            name for name in app.tasks
            if not name.startswith('celery.') and name != 'task.tasks.download_audio_task'
            and queue_of(name) == DOWNLOAD_QUEUE_NAME
        )
        self.assertEqual(elsewhere, [])
        self.assertEqual(queue_of('common.record_heartbeat'), 'celery')

    def test_the_heartbeat_is_scheduled_under_a_real_task_name(self):
        from config.celery import app

        entry = app.conf.beat_schedule['system-heartbeat']
        self.assertEqual(entry['task'], 'common.record_heartbeat')
        self.assertIn('common.record_heartbeat', app.tasks)


class EndpointTests(ReadinessTestCase):
    URL = '/api/ready/'

    def setUp(self):
        super().setUp()
        self.admin = Account.objects.create_user('ready_a', 'ready_a@test.local', 'Readypw_2026!')
        self.admin.is_staff = True
        self.admin.save()
        self.user = Account.objects.create_user('ready_u', 'ready_u@test.local', 'Readypw_2026!')

    def _as(self, account):
        client = APIClient()
        client.force_authenticate(account)
        return client

    def test_liveness_stays_cheap_and_open(self):
        with self.assertNumQueries(0):
            response = APIClient().get('/api/ping/')

        self.assertEqual(response.status_code, 200)
        self.broadcast.assert_not_called()

    def test_liveness_says_nothing_about_the_worker(self):
        self.broadcast.return_value = []

        self.assertEqual(APIClient().get('/api/ping/').status_code, 200)

    def test_details_are_for_admins_only(self):
        self.assertIn(APIClient().get(self.URL).status_code, (401, 403))
        self.assertEqual(self._as(self.user).get(self.URL).status_code, 403)

    def test_ready_is_200(self):
        response = self._as(self.admin).get(self.URL)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['ready'])

    @override_settings(EMAIL_VERIFICATION_REQUIRED=True, EMAIL_HOST='')
    def test_required_email_without_smtp_fails_readiness_only(self):
        response = self._as(self.admin).get(self.URL)
        self.assertEqual(response.status_code, 503)
        check = response.data['checks']['email_verification']
        self.assertFalse(check['ok'])
        self.assertIn('EMAIL_HOST', check['detail'])
        self.assertEqual(APIClient().get('/api/ping/').status_code, 200)
        with self.assertRaises(SystemExit) as stopped:
            call_command('readiness', stdout=StringIO())
        self.assertEqual(stopped.exception.code, 1)

    def test_email_configurations_that_do_not_block_readiness(self):
        for required, host in [(True, 'mail.example.invalid'), (False, ''), (False, 'mail.example.invalid')]:
            with self.subTest(required=required, host=host), self.settings(
                EMAIL_VERIFICATION_REQUIRED=required, EMAIL_HOST=host,
            ):
                self.assertEqual(self._as(self.admin).get(self.URL).status_code, 200)

    def test_not_ready_is_503_with_the_detail(self):
        self.broadcast.return_value = DUPLICATE_GENERAL

        response = self._as(self.admin).get(self.URL)

        self.assertEqual(response.status_code, 503)
        self.assertFalse(response.data['checks']['worker']['ok'])
        self.assertIn('downloads', response.data['checks']['worker']['detail'])


class CommandTests(ReadinessTestCase):
    def test_exits_zero_when_ready(self):
        output = StringIO()

        call_command('readiness', stdout=output)

        self.assertIn('"ready": true', output.getvalue())

    def test_exits_non_zero_when_not_ready(self):
        self.broadcast.return_value = DUPLICATE_GENERAL

        with self.assertRaises(SystemExit) as stopped:
            call_command('readiness', stdout=StringIO())

        self.assertEqual(stopped.exception.code, 1)
