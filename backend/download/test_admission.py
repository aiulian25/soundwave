"""Account queue capacity across explicit requests and dismissal records."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from django.contrib import admin
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from audio.models import Audio
from download.claims import claim_download
from download.models import DownloadQueue
from user.models import Account


@override_settings(MAX_UNFINISHED_DOWNLOADS_PER_USER=1)
class QueueAdmissionTests(TestCase):
    def setUp(self):
        self.owner = Account.objects.create_user('one', 'one@example.test')
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.dispatch = self.enterContext(mock.patch('task.tasks.download_audio_task.delay'))
        self.enterContext(mock.patch('download.serializers.check_public_http_url', return_value=(True, None)))
        broker = self.enterContext(mock.patch('download.broker_room.Redis.from_url'))
        self.waiting = broker.return_value.llen
        self.waiting.return_value = 0
        self.track = Audio.objects.create(
            owner=self.owner, youtube_id='target', title='Target', channel_id='UC', channel_name='Source',
            duration=1, file_path='', file_size=0, published_date=timezone.now(),
        )

    def row(self, key, status, **fields):
        return DownloadQueue.objects.create(
            owner=self.owner, youtube_id=key, url=f'https://www.youtube.com/watch?v={key}', status=status, **fields,
        )

    def download(self):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post('/api/audio/target/', {'action': 'download'}, format='json')

    def links(self, *urls, start=True):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post('/api/download/', {'urls': urls, 'auto_start': start}, format='json')

    def test_full_account_cannot_add_a_track_or_reactivate_a_completed_row(self):
        self.row('waiting', 'failed')
        self.assertEqual(self.download().status_code, 403)
        self.assertEqual(DownloadQueue.objects.count(), 1)
        done = self.row('target', 'completed')
        self.assertEqual(self.download().status_code, 403)
        self.assertEqual(self.links(done.url).status_code, 403)
        self.assertEqual(self.links(done.url, start=False).status_code, 201)
        root = self.enterContext(TemporaryDirectory())
        self.enterContext(override_settings(MEDIA_ROOT=root))
        self.track.file_path = 'present.opus'
        (Path(root) / self.track.file_path).write_bytes(b'present')
        self.track.save(update_fields=['file_path'])
        self.assertEqual(self.links(done.url).status_code, 201)
        self.assertEqual(self.download().json()['status'], 'already_downloaded')
        done.refresh_from_db()
        self.assertEqual(done.status, 'completed')
        self.dispatch.assert_not_called()

    def test_mixed_batch_is_atomic_and_aliases_spend_one_slot(self):
        done = self.row('target', 'completed')
        alias = 'https://youtu.be/target'
        response = self.links(alias, 'https://youtu.be/other', done.url)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(DownloadQueue.objects.get().status, 'completed')
        self.dispatch.assert_not_called()
        response = self.links(alias, done.url)
        self.assertEqual([r['id'] for r in response.json()], [done.pk, done.pk])
        self.dispatch.assert_called_once_with(done.pk)

    def test_parked_work_can_start_above_limit_and_is_claimed_once(self):
        self.row('existing', 'failed')
        parked = self.row('target', 'pending')
        self.assertEqual(self.download().status_code, 202)
        parked.refresh_from_db()
        self.assertTrue(parked.auto_start)
        self.assertEqual(self.download().json()['status'], 'pending')
        token = claim_download(parked.pk)
        self.assertIsNotNone(token)
        self.assertEqual(self.download().json()['status'], 'downloading')
        self.assertIsNone(claim_download(parked.pk))
        self.dispatch.assert_called_once_with(parked.pk)

    def test_track_request_keeps_a_dismissal_until_explicit_link_resubmission(self):
        ignored = self.row('target', 'ignored')
        response = self.download()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'ignored')
        self.assertNotIn('progress', response.json()['detail'])
        self.dispatch.assert_not_called()
        self.assertEqual(self.links(ignored.url).status_code, 201)
        self.dispatch.assert_called_once_with(ignored.pk)

    def test_completed_restart_with_no_broker_room_stays_wanted(self):
        completed = self.row('target', 'completed', completed_date=timezone.now())
        self.waiting.return_value = 1000
        response = self.download()
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()['status'], 'pending')
        completed.refresh_from_db()
        self.assertEqual((completed.status, completed.auto_start, completed.completed_date), ('pending', True, None))
        self.dispatch.assert_not_called()

    def test_new_track_preserves_metadata_and_uses_the_current_admin_exemption(self):
        self.row('existing', 'failed')
        Account.objects.filter(pk=self.owner.pk).update(is_admin=True)
        self.assertEqual(self.download().status_code, 202)
        job = DownloadQueue.objects.get(youtube_id='target')
        self.assertEqual((job.title, job.channel_name, job.auto_start), ('Target', 'Source', True))
        self.dispatch.assert_called_once_with(job.pk)

    def test_deletion_never_loses_a_track_when_its_tombstone_cannot_fit(self):
        occupied = self.row('existing', 'failed')
        for previous in (None, 'completed'):
            if previous:
                self.row('target', previous)
            response = self.client.delete('/api/audio/target/')
            self.assertEqual(response.status_code, 403)
            self.assertTrue(Audio.objects.filter(pk=self.track.pk).exists())
            self.assertFalse(DownloadQueue.objects.filter(status='ignored').exists())
        occupied.delete()
        self.assertEqual(self.client.delete('/api/audio/target/').status_code, 204)
        self.assertEqual(DownloadQueue.objects.get().status, 'ignored')

    def test_deletion_reuses_a_manual_link_at_capacity_and_preserves_its_identity(self):
        parked = self.row('target', 'pending')
        DownloadQueue.objects.filter(pk=parked.pk).update(youtube_id='')
        self.assertEqual(self.client.delete('/api/audio/target/').status_code, 204)
        marker = DownloadQueue.objects.get()
        self.assertEqual((marker.pk, marker.status, marker.youtube_id), (parked.pk, 'ignored', 'target'))

    def test_admin_form_checks_the_destination_owner_and_allows_no_growth(self):
        existing = self.row('existing', 'failed')
        completed = self.row('target', 'completed')
        request = RequestFactory().get('/')
        request.user = Account.objects.create_superuser('editor', 'editor@example.test', 'Synthetic_test_29')
        form = admin.site.get_model_admin(DownloadQueue).get_form(request)
        data = {'owner': self.owner.pk, 'status': 'pending', 'retry_count': 0}
        moving = DownloadQueue.objects.create(owner=request.user, url='https://example.test/moving')
        for row in (None, completed, moving):
            edit = form(data={**data, 'url': row.url if row else 'https://example.test/new'}, instance=row)
            self.assertIn('queue is full', str(edit.errors))
        retry = form(data={**data, 'url': existing.url}, instance=existing)
        self.assertTrue(retry.is_valid(), retry.errors)
