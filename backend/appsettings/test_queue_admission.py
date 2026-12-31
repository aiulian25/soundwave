"""Restore and interrupted-restore repair share the destination's queue budget."""

from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.db import transaction
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from appsettings import backup, backup_format
from audio.models import Audio
from channel.models import Channel
from download.models import DownloadQueue
from user.models import Account, UserConfig


def definition(*videos):
    return {
        'schema_version': 1, 'app': 'soundwave', 'exported_at': '2026-01-01T00:00:00Z',
        'audio': [{'youtube_id': key} for key in videos],
        'channels': [{'channel_id': 'UC_restore'}], 'playlists': [], 'smart_playlists': [],
        'user_config': {'volume': 42},
    }


@override_settings(MAX_UNFINISHED_DOWNLOADS_PER_USER=3)
class RestoreAdmissionTests(TransactionTestCase):
    def setUp(self):
        self.owner = Account.objects.create_user('restore_queue', 'restore@example.test')
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.dispatch = self.enterContext(mock.patch('task.tasks.download_audio_task.delay'))
        self.enterContext(mock.patch('download.broker_room.download_message_room', return_value=10))

    def queue(self, key, status):
        return DownloadQueue.objects.create(
            owner=self.owner, url=f'https://www.youtube.com/watch?v={key}', youtube_id=key, status=status,
        )

    def restore(self, data, *, preview=False, expected=200):
        url = '/api/appsettings/restore/' + ('?dry_run=1' if preview else '')
        response = self.client.post(url, data, format='json')
        self.assertEqual(response.status_code, expected, response.content)
        return response.json()

    def test_two_new_jobs_with_one_slot_refuse_both_formats_before_import(self):
        self.queue('old', 'ignored')
        self.queue('busy', 'pending')
        original = list(DownloadQueue.objects.order_by('pk').values())
        config = UserConfig.objects.create(user=self.owner, volume=77)
        data = definition('one', 'two')
        multipart = backup_format.pack(data, backup._section_limits(), backup.MAX_PART_BYTES, backup.MAX_PARTS)
        for payload in (data, multipart):
            for preview in (True, False):
                with self.subTest(version=payload['schema_version'], preview=preview), transaction.atomic():
                    error = self.restore(payload, preview=preview, expected=403)['error']
                    self.assertIn('queue is full', error.lower())
                    self.assertRegex(error, r'\b2\b')
                    self.assertRegex(error, r'\b1\b')
                    self.assertEqual(UserConfig.objects.get(pk=config.pk).updated_at, config.updated_at)
                    self.assertFalse(Channel.objects.exists())
                    self.assertFalse(Audio.objects.exists())
                    self.assertEqual(list(DownloadQueue.objects.order_by('pk').values()), original)
        self.dispatch.assert_not_called()

    def test_only_completed_restart_needs_room_and_no_growth_reimport_works_above_limit(self):
        failed = self.queue('failed', 'failed')
        completed = self.queue('missing', 'completed')
        ignored = self.queue('ignored', 'ignored')
        data = definition('failed', 'missing', 'ignored')
        self.assertEqual(self.restore(data, preview=True)['summary']['downloads_to_enqueue'], 2)
        self.dispatch.assert_not_called()
        self.assertEqual(self.restore(data)['summary']['downloads_enqueued'], 2)
        self.assertCountEqual(self.dispatch.call_args_list, [mock.call(failed.pk), mock.call(completed.pk)])
        ignored.refresh_from_db()
        self.assertEqual(ignored.status, 'ignored')
        self.dispatch.reset_mock()
        with self.settings(MAX_UNFINISHED_DOWNLOADS_PER_USER=1):
            self.assertEqual(self.restore(data, preview=True)['summary']['downloads_to_enqueue'], 0)
            self.assertEqual(self.restore(data)['summary']['downloads_enqueued'], 0)
            self.restore(definition('extra'), expected=403)
        self.assertEqual(DownloadQueue.objects.count(), 3)
        self.dispatch.assert_not_called()

    @override_settings(MAX_UNFINISHED_DOWNLOADS_PER_USER=1)
    def test_apply_rechecks_room_after_preview(self):
        self.queue('missing', 'completed')
        data = definition('missing')
        self.assertEqual(self.restore(data, preview=True)['summary']['downloads_to_enqueue'], 1)
        self.queue('newer', 'pending')
        self.restore(data, expected=403)
        self.assertEqual(DownloadQueue.objects.get(youtube_id='missing').status, 'completed')
        self.assertFalse(Audio.objects.exists())
        self.assertFalse(UserConfig.objects.exists())
        self.dispatch.assert_not_called()

    @override_settings(MAX_UNFINISHED_DOWNLOADS_PER_USER=1)
    def test_admin_is_exempt(self):
        self.owner.is_admin = True
        self.owner.save(update_fields=['is_admin'])
        data = definition('one', 'two')
        self.assertEqual(self.restore(data, preview=True)['summary']['downloads_to_enqueue'], 2)
        self.assertEqual(self.restore(data)['summary']['downloads_enqueued'], 2)
        self.assertEqual(self.dispatch.call_count, 2)

    @override_settings(MAX_UNFINISHED_DOWNLOADS_PER_USER=500)
    def test_repair_budgets_across_batches_and_can_resume_after_room_opens(self):
        Audio.objects.bulk_create([
            Audio(owner=self.owner, youtube_id=f'track{i}', title='Missing', channel_id='UC', channel_name='C',
                  duration=1, file_path='', file_size=0, published_date=timezone.now())
            for i in range(501)
        ])

        def repair(*args):
            output = StringIO()
            call_command('reconcile_restore_downloads', '--owner', self.owner.username, *args, stdout=output)
            return output.getvalue().splitlines()

        preview = repair()
        self.assertFalse(DownloadQueue.objects.exists())
        applied = repair('--apply')
        for lines, action in ((preview, 'Would queue'), (applied, 'Queued')):
            self.assertEqual(lines[0], f'{action} 500 missing restore download(s).')
            self.assertIn('deferred', lines[1].lower())
            self.assertRegex(lines[1], r'\b1\b')
        self.assertEqual(DownloadQueue.objects.filter(status='pending', auto_start=True).count(), 500)
        self.assertIn('Queued 0 ', repair('--apply')[0])
        DownloadQueue.objects.filter(pk=DownloadQueue.objects.first().pk).update(status='completed')
        self.assertIn('Queued 1 ', repair('--apply')[0])
        self.assertEqual(DownloadQueue.objects.exclude(status='completed').count(), 500)
        self.assertEqual(DownloadQueue.objects.count(), 501)
        self.dispatch.assert_not_called()
