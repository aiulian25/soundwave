from io import StringIO
from unittest import mock

from django.core.management import CommandError, call_command
from django.test import TestCase

from config.celery import app
from task.tasks import update_subscriptions_task


class DispatchReportTests(TestCase):
    @mock.patch('task.tasks.download_channel_task.delay', side_effect=OSError)
    @mock.patch('task.tasks.download_playlist_task.delay', side_effect=[OSError(), None])
    @mock.patch('task.tasks.Channel.objects.filter')
    @mock.patch('playlist.models.Playlist.objects.filter')
    def test_rejected_dispatches_are_counted_and_do_not_stop_other_sends(self, playlists, channels, send, other):
        for query, ids in ((playlists, [1, 2]), (channels, [3])):
            query.return_value.count.return_value = len(ids)
            query.return_value.__iter__.return_value = [mock.Mock(id=i) for i in ids]
        with self.assertLogs('task.tasks', 'INFO') as logs:
            summary = update_subscriptions_task()
        self.assertEqual(send.call_args_list, [mock.call(1), mock.call(2)])
        other.assert_called_once_with(3)
        for counts in ('playlists attempted=2 accepted=1 failed=1', 'channels attempted=1 accepted=0 failed=1'):
            self.assertIn(counts, summary)
            self.assertIn(counts, ' '.join(logs.output))

    def test_cycle_error_propagates(self):
        with mock.patch('playlist.models.Playlist.objects.filter', side_effect=RuntimeError), self.assertRaises(RuntimeError):
            update_subscriptions_task()


class DiagnosticTests(TestCase):
    def setUp(self):
        self.out = StringIO()
        self.inspector = self.enterContext(mock.patch('celery.app.control.Inspect')).return_value
        self.inspector.active.return_value = {'worker': [{}]}
        self.redis = self.enterContext(mock.patch('redis.Redis.from_url')).return_value
        self.redis.llen.side_effect = {'celery': 4, 'downloads': 7}.__getitem__
        self.purge = self.enterContext(mock.patch.object(app.control, 'purge'))

    def test_read_only_report(self):
        call_command('sync_diagnostics', stdout=self.out)
        self.purge.assert_not_called()
        for text in ('Active tasks: 1', 'celery: 4', 'downloads: 7', 'Database'):
            self.assertIn(text, self.out.getvalue())

    def test_purge_reports_only_returned_messages(self):
        self.purge.return_value = 3
        call_command('sync_diagnostics', '--clear-redis', stdout=self.out)
        self.purge.assert_called_once_with()
        for text in ('Purged 3', 'running', 'database'):
            self.assertIn(text, self.out.getvalue())

    def test_failed_purge_fails_command(self):
        self.purge.side_effect = OSError
        with self.assertRaises(CommandError):
            call_command('sync_diagnostics', '--clear-redis', stdout=self.out)
        self.assertNotIn('Diagnostics complete', self.out.getvalue())
