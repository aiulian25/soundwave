"""Failed-download actions must distinguish one row from an intentional bulk request."""

from unittest import mock

from django.db import transaction
from django.test import TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient

from audio.models import Audio
from download.models import DownloadQueue
from user.models import Account


RETRY = '/api/download/retry/'
IGNORE = '/api/download/ignore/'


class FailedActionTests(TransactionTestCase):
    def setUp(self):
        self.owner = Account.objects.create_user('listener', 'listener@example.test')
        other = Account.objects.create_user('other', 'other@example.test')
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.first, self.second, self.pending, self.foreign = [
            DownloadQueue.objects.create(
                owner=owner, url=f'https://www.youtube.com/watch?v={key}', youtube_id=key,
                status=status, error_message='interrupted', retry_count=2,
            )
            for owner, key, status in (
                (self.owner, 'FIRST', 'failed'), (self.owner, 'SECOND', 'failed'),
                (self.owner, 'WAITING', 'pending'), (other, 'FOREIGN', 'failed'),
            )
        ]
        self.dispatch = self.enterContext(mock.patch('task.tasks.download_audio_task.delay'))
        self.room = self.enterContext(mock.patch('download.views.download_message_room', return_value=10))

    def snapshot(self):
        return list(DownloadQueue.objects.order_by('pk').values())

    def test_malformed_selectors_never_choose_one_or_all(self):
        original = self.snapshot()
        for url in (RETRY, IGNORE):
            for value in (0, None, False, True, '', ' ', 'wrong', str(self.first.pk), -1,
                          1.5, float(self.first.pk), 2**63, [], {}, [self.first.pk]):
                with self.subTest(url=url, value=value), transaction.atomic():
                    response = self.client.post(url, {'id': value}, format='json')
                    self.assertEqual(response.status_code, 400)
                    self.assertIn('id', response.json())
                    self.assertEqual(self.snapshot(), original)
        self.dispatch.assert_not_called()
        self.room.assert_not_called()

    def test_bad_envelopes_and_ambiguous_selectors_do_not_request_bulk(self):
        original = self.snapshot()
        for url in (RETRY, IGNORE):
            for body in ('null', '[]', 'false', '0', '{"ids":[1]}', '{"ID":1}'):
                with self.subTest(url=url, body=body), transaction.atomic():
                    response = self.client.post(url, body, content_type='application/json')
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(self.snapshot(), original)
            for data in ({'id': ''}, {'id': ['1', '2']}):
                with self.subTest(url=url, form=data), transaction.atomic():
                    self.assertEqual(self.client.post(url, data, format='multipart').status_code, 400)
                    self.assertEqual(self.snapshot(), original)
            with self.subTest(url=url, query=True), transaction.atomic():
                self.assertEqual(self.client.post(url + '?id=1', {}, format='json').status_code, 400)
                self.assertEqual(self.snapshot(), original)
        self.dispatch.assert_not_called()

    def test_unavailable_ids_keep_the_single_row_response(self):
        original = self.snapshot()
        for url in (RETRY, IGNORE):
            for pk in (self.foreign.pk, self.pending.pk, 2**63 - 1):
                with self.subTest(url=url, pk=pk):
                    response = self.client.post(url, {'id': pk}, format='json')
                    self.assertEqual(response.status_code, 404)
                    self.assertEqual(response.json(), {'error': 'Download not found or not failed'})
        self.assertEqual(self.snapshot(), original)
        self.dispatch.assert_not_called()

    def test_decimal_form_id_targets_only_one_failed_download(self):
        response = self.client.post(IGNORE, {'id': str(self.first.pk)}, format='multipart')
        self.assertEqual(response.json(), {'detail': 'Download dismissed', 'id': self.first.pk})
        self.assertEqual(list(DownloadQueue.objects.filter(status='ignored')), [self.first])
        self.assertEqual(self.client.post(IGNORE, {}).json()['count'], 1)
        self.foreign.refresh_from_db()
        self.assertEqual(self.foreign.status, 'failed')

    def test_bulk_counts_only_owned_failures_and_dispatches_each_id_after_commit(self):
        with transaction.atomic():
            response = self.client.post(RETRY, {}, format='json')
            self.assertEqual(response.json(), {'detail': 'Queued 2 downloads for retry', 'count': 2})
            self.dispatch.assert_not_called()
        self.assertCountEqual(self.dispatch.call_args_list, [mock.call(self.first.pk), mock.call(self.second.pk)])
        self.assertEqual(list(DownloadQueue.objects.filter(status='failed')), [self.foreign])
        self.assertEqual(self.client.post(RETRY).json()['count'], 0)
        self.assertEqual(self.dispatch.call_count, 2)

    def make_track(self, key):
        Audio.objects.create(
            owner=self.owner, youtube_id=key, title=key, channel_id='UC', channel_name='Channel',
            duration=1, file_path='', file_size=0, published_date=timezone.now(),
        )

    def test_a_new_track_dispatches_once_on_commit(self):
        self.make_track('NEW')
        with transaction.atomic():
            for expected in (202, 200):
                response = self.client.post('/api/audio/NEW/', {'action': 'download'}, format='json')
                self.assertEqual(response.status_code, expected)
            self.dispatch.assert_not_called()
        row = DownloadQueue.objects.get(owner=self.owner, youtube_id='NEW')
        self.assertEqual((row.status, row.auto_start), ('pending', True))
        self.dispatch.assert_called_once_with(row.pk)

    def test_single_and_track_requests_never_publish_a_rolled_back_change(self):
        original = self.snapshot()
        for key in ('FIRST', 'NEW'):
            self.make_track(key)
        for url, data, expected in (
            (RETRY, {'id': self.first.pk}, 200),
            ('/api/audio/FIRST/', {'action': 'download'}, 202),
            ('/api/audio/NEW/', {'action': 'download'}, 202),
        ):
            with self.subTest(url=url):
                with transaction.atomic():
                    self.assertEqual(self.client.post(url, data, format='json').status_code, expected)
                    transaction.set_rollback(True)
                self.dispatch.assert_not_called()
                self.assertEqual(self.snapshot(), original)
