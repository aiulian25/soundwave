"""Track actions must survive stale reads and never reinsert a deleted row."""

from requests.exceptions import ConnectionError
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from queue import Queue
from unittest import mock, skipUnless

from django.db import connection, transaction
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient

from audio.metadata_fetcher import MetadataResult, metadata_fetcher
from audio.models import Audio
from audio.models_local import LocalAudio
from audio.views_local import LocalAudioViewSet
from user.models import Account


TRACK = '/api/audio/song/'
APPLY = TRACK + 'metadata/apply/'
AUTO = TRACK + 'metadata/auto/'
TOGGLE = {'action': 'toggle_favorite'}


def downloaded(owner):
    return Audio.objects.create(
        owner=owner, youtube_id='song', title='Original', channel_id='UC', channel_name='Channel',
        duration=60, file_path='', file_size=0, published_date=timezone.now(),
    )


class TrackFixtures:
    def setUp(self):
        super().setUp()
        self.owner = Account.objects.create_user('listener', 'listener@test.invalid')
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.track = downloaded(self.owner)
        self.local = LocalAudio.objects.create(
            owner=self.owner, title='Original', file='local.mp3', original_filename='local.mp3', file_size=1,
        )
        self.url = f'/api/audio/local-audio/{self.local.pk}/'
        self.play = self.url + 'play/'
        self.favorite = self.url + 'toggle_favorite/'


class TrackEditTests(TrackFixtures, TestCase):
    def test_plays_from_two_old_copies_preserve_a_rename_and_the_latest_play_time(self):
        second = LocalAudio.objects.get(pk=self.local.pk)
        later = timezone.now() + timedelta(minutes=1)
        LocalAudio.objects.filter(pk=self.local.pk).update(title='Renamed', last_played=later)
        with mock.patch.object(LocalAudioViewSet, 'get_object', side_effect=[self.local, second]):
            for _ in range(2):
                self.assertEqual(self.client.post(self.play).json(), {'message': 'Play count updated'})
        self.local.refresh_from_db()
        self.assertEqual((self.local.title, self.local.play_count, self.local.last_played), ('Renamed', 2, later))

    def test_multipart_rename_keeps_omitted_favorite_and_returns_current_fields(self):
        LocalAudio.objects.filter(pk=self.local.pk).update(is_favorite=True, play_count=9, notes='New notes')
        with mock.patch.object(LocalAudioViewSet, 'get_object', return_value=self.local):
            response = self.client.put(self.url, {'title': 'Renamed'}, format='multipart')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), self.client.get(self.url).json())
        self.local.refresh_from_db()
        self.assertEqual((self.local.title, self.local.notes, self.local.play_count), ('Renamed', 'New notes', 9))
        self.assertTrue(self.local.is_favorite)
        response = self.client.patch(self.url, {'is_favorite': 'false'}, format='multipart')
        self.assertIs(response.json()['is_favorite'], False)

    def test_admin_can_toggle_a_filtered_upload_but_another_listener_cannot(self):
        other = Account.objects.create_user('other', 'other@test.invalid')
        self.client.force_authenticate(other)
        for url in (self.play, self.favorite, TRACK):
            self.assertEqual(self.client.post(url, TOGGLE).status_code, 404)
        self.owner.is_admin = True
        self.client.force_authenticate(self.owner)
        LocalAudio.objects.filter(pk=self.local.pk).update(owner=other, is_favorite=True)
        response = self.client.post(self.favorite + '?favorites=true')
        self.assertEqual(response.json(), {'message': 'Favorite status updated', 'is_favorite': False})
        self.local.refresh_from_db()
        self.assertFalse(self.local.is_favorite)

    def test_bad_metadata_never_changes_the_row_or_file(self):
        Audio.objects.filter(pk=self.track.pk).update(file_path='original.mp3', album='Keep')
        original = Audio.objects.values().get()
        with mock.patch('audio.storage_service.publish_tagged_copy') as isolate, \
                mock.patch('audio.tag_writer.write_metadata_to_file') as tags, \
                mock.patch.object(metadata_fetcher, 'get_recording_details') as lookup:
            for field, value in (
                ('year', 'later'), ('genre', 'x' * 101), ('album', 'x' * 501), ('source', None),
                ('track_number', 2**31), ('artist', 12), ('cover_art_url', 'invalid'),
                ('musicbrainz_id', 'x' * 51), ('album', None), ('source', 'x' * 51),
            ):
                with self.subTest(field=field, value=str(value)[:10]):
                    response = self.client.post(APPLY, {'artist': 'Changed', field: value}, format='json')
                    self.assertEqual(response.status_code, 400)
                    self.assertIn(field, response.json())
                    self.assertEqual(Audio.objects.values().get(), original)
            lookup.assert_not_called()
            lookup.return_value = MetadataResult(genre='x' * 101)
            response = self.client.post(APPLY, {'musicbrainz_id': 'recording'}, format='json')
            self.assertEqual(response.status_code, 400)
            self.assertIn('genre', response.json())
            self.assertEqual(Audio.objects.values().get(), original)
            isolate.assert_not_called()
            tags.assert_not_called()

    def test_valid_metadata_clears_and_omissions(self):
        Audio.objects.filter(pk=self.track.pk).update(album='Old', year=2000, genre='Keep')
        response = self.client.post(APPLY, {'artist': ' Name ', 'album': '', 'year': None}, format='json')
        self.assertEqual(response.status_code, 200)
        self.track.refresh_from_db()
        self.assertEqual((self.track.artist, self.track.album, self.track.year, self.track.genre),
                         (' Name ', '', None, 'Keep'))

    def test_manual_metadata_writes_only_supplied_fields_and_tags_the_current_track(self):
        Audio.objects.filter(pk=self.track.pk).update(
            title='Renamed', album='Latest', is_favorite=True, play_count=8, year=2003, file_path='current.mp3',
        )
        from django.shortcuts import get_object_or_404
        from django.test import override_settings
        from pathlib import Path
        from tempfile import TemporaryDirectory

        media = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(override_settings(MEDIA_ROOT=str(media)))
        (media / 'current.mp3').write_bytes(b'current')

        def stale_lookup(model, *args, **kwargs):
            if model is Audio and 'youtube_id' in kwargs:
                return self.track
            return get_object_or_404(model, *args, **kwargs)

        with mock.patch('audio.views.get_object_or_404', side_effect=stale_lookup), \
                mock.patch('audio.tag_writer.write_metadata_to_file') as tags:
            response = self.client.post(APPLY, {'artist': 'Edited', 'year': None, 'play_count': 0}, format='json')
        self.track.refresh_from_db()
        self.assertEqual((self.track.artist, self.track.album, self.track.year), ('Edited', 'Latest', None))
        self.assertEqual((self.track.title, self.track.play_count, self.track.is_favorite), ('Renamed', 8, True))
        self.assertEqual(response.json()['audio'], self.client.get(TRACK).json())
        staged = Path(tags.call_args.kwargs['file_path'])
        self.assertEqual(staged, media / self.track.file_path)
        self.assertNotEqual(staged, media / 'current.mp3')
        self.assertEqual(staged.read_bytes(), b'current')
        self.assertEqual(tags.call_args.kwargs['album'], 'Latest')

    def test_provider_omissions_keep_changes_committed_during_lookup(self):
        def details(recording_id):
            Audio.objects.filter(pk=self.track.pk).update(album='New album', play_count=4, is_favorite=True)
            return MetadataResult(artist='Matched', musicbrainz_id=recording_id)

        with mock.patch.object(metadata_fetcher, 'get_recording_details', side_effect=details):
            response = self.client.post(APPLY, {'musicbrainz_id': 'recording'}, format='json')
        self.track.refresh_from_db()
        self.assertEqual((self.track.artist, self.track.musicbrainz_id), ('Matched', 'recording'))
        self.assertEqual((self.track.album, self.track.play_count, self.track.is_favorite), ('New album', 4, True))
        self.assertEqual(response.json()['audio'], self.client.get(TRACK).json())

    def test_automatic_lookup_cannot_edit_a_replacement_with_the_same_public_id(self):
        def replace(**_kwargs):
            Audio.objects.filter(pk=self.track.pk).delete()
            downloaded(self.owner)
            return [MetadataResult(artist='Wrong track', confidence=0.9)]

        with mock.patch.object(metadata_fetcher, 'search_musicbrainz', side_effect=replace), \
                mock.patch('audio.tag_writer.write_metadata_to_file') as tags:
            response = self.client.post(AUTO)
        self.assertEqual(response.status_code, 404)
        self.assertNotEqual(Audio.objects.get().pk, self.track.pk)
        self.assertEqual(Audio.objects.get().artist, '')
        tags.assert_not_called()


@skipUnless(connection.vendor == 'postgresql', 'Requires concurrent PostgreSQL transactions')
class ConcurrentTrackEditTests(TrackFixtures, TransactionTestCase):
    def race(self, change, *requests):
        """Hold an uncommitted edit until every request has reached its first conflicting write."""
        pids = Queue()

        def send(request):
            method, url, data = request
            client = APIClient()
            client.force_authenticate(self.owner)
            try:
                with connection.cursor() as cursor:
                    cursor.execute('SELECT pg_backend_pid()')
                    pids.put(cursor.fetchone()[0])
                return getattr(client, method)(url, data, format='multipart' if url.startswith(self.url) else 'json')
            finally:
                connection.close()

        with ThreadPoolExecutor(len(requests)) as pool:
            with transaction.atomic(), connection.cursor() as cursor:
                change()
                pending = [pool.submit(send, request) for request in requests]
                workers = [pids.get(timeout=5) for _ in requests]
                deadline = time.monotonic() + 5
                while True:
                    # A later writer may be waiting on another writer in the same queue.
                    cursor.execute('SELECT count(*) FROM unnest(%s::int[]) AS w(pid) '
                                   'WHERE cardinality(pg_blocking_pids(pid)) > 0', [workers])
                    if cursor.fetchone()[0] == len(workers):
                        break
                    if any(job.done() for job in pending) or time.monotonic() >= deadline:
                        self.fail('Track requests did not overlap at the locked row')
                    time.sleep(0.01)
            return [job.result(timeout=5) for job in pending]

    def test_concurrent_first_splits_publish_one_set(self):
        from audio.models_segments import AudioSegment

        Audio.objects.filter(pk=self.track.pk).update(description='0:00 First\n0:30 Second')
        request = ('post', TRACK + 'split/', {})
        replies = self.race(
            lambda: Audio.objects.select_for_update().get(pk=self.track.pk), request, request,
        )
        self.track.refresh_from_db()
        for response in replies:
            self.assertEqual(response.status_code, 201)
            self.assertEqual(response.data['count'], 2)
            self.assertEqual(response.data['audio']['chapters'], self.track.chapters)
        self.assertEqual(list(AudioSegment.objects.filter(audio=self.track).values_list(
            'order', 'start_seconds', 'end_seconds',
        )), [(0, 0, 30), (1, 30, 60)])

    def test_two_plays_rename_and_favorite_survive_together(self):
        first, second, rename, favorite = self.race(
            lambda: LocalAudio.objects.filter(pk=self.local.pk).update(artist='New artist'),
            ('post', self.play, {}), ('post', self.play, {}),
            ('patch', self.url, {'title': 'Renamed'}), ('post', self.favorite, {}),
        )
        for response in (first, second, rename, favorite):
            self.assertEqual(response.status_code, 200)
        self.local.refresh_from_db()
        self.assertEqual((self.local.play_count, self.local.title, self.local.artist), (2, 'Renamed', 'New artist'))
        self.assertIsNotNone(self.local.last_played)
        self.assertTrue(self.local.is_favorite)
        self.assertEqual(favorite.json()['is_favorite'], self.local.is_favorite)
        self.assertEqual(rename.json()['artist'], self.local.artist)
        self.assertEqual(rename.json()['title'], self.local.title)
        self.assertEqual(self.client.get(self.url).json()['play_count'], 2)

    def test_two_favorite_toggles_and_metadata_preserve_downloaded_track_edits(self):
        first, second, edit = self.race(
            lambda: Audio.objects.filter(pk=self.track.pk).update(play_count=7, rating=4),
            ('post', TRACK, TOGGLE), ('post', TRACK, TOGGLE), ('post', APPLY, {'artist': 'Edited'}),
        )
        self.assertCountEqual([first.json()['is_favorite'], second.json()['is_favorite']], [True, False])
        self.track.refresh_from_db()
        self.assertFalse(self.track.is_favorite)
        self.assertEqual((self.track.play_count, self.track.rating, self.track.artist), (7, 4, 'Edited'))
        self.assertEqual(edit.json()['audio']['play_count'], 7)
        self.assertEqual(self.client.get(TRACK).json()['is_favorite'], self.track.is_favorite)

    def test_concurrent_deletion_is_final(self):
        def delete():
            LocalAudio.objects.filter(pk=self.local.pk).delete()
            Audio.objects.filter(pk=self.track.pk).delete()

        responses = self.race(
            delete, ('post', self.play, {}), ('post', self.favorite, {}),
            ('patch', self.url, {'title': 'Late'}), ('post', TRACK, TOGGLE), ('post', APPLY, {'genre': 'Late'}),
        )
        self.assertFalse(LocalAudio.objects.exists())
        self.assertFalse(Audio.objects.exists())
        self.assertEqual([response.status_code for response in responses], [404] * len(responses))


class AutoFetchOutcomeTests(TrackFixtures, TestCase):
    """FIX-041: the answer says whether a match was applied, and why not when it was not."""

    def fetch(self, matches):
        with mock.patch.object(metadata_fetcher, 'search_musicbrainz', return_value=matches), \
                mock.patch.object(metadata_fetcher, 'get_recording_details', return_value=None):
            return self.client.post(AUTO)

    def stored(self):
        return Audio.objects.filter(pk=self.track.pk).values('artist', 'album').get()

    def test_nothing_found_is_reported_as_no_match_and_changes_nothing(self):
        response = self.fetch([])

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['outcome'], 'no_match')
        self.assertEqual(response.data['message'], 'No metadata found')
        self.assertEqual(response.data['audio']['title'], 'Original')
        self.assertEqual(self.stored(), {'artist': '', 'album': ''})

    def test_a_weak_match_is_reported_as_low_confidence_and_changes_nothing(self):
        response = self.fetch([MetadataResult(title='Other', artist='Someone', album='Wrong', confidence=0.3)])

        self.assertEqual(response.data['outcome'], 'low_confidence')
        self.assertEqual(response.data['best_match'], {'title': 'Other', 'artist': 'Someone', 'confidence': 0.3})
        self.assertEqual(self.stored(), {'artist': '', 'album': ''})

    def test_a_confident_match_is_reported_as_applied_and_stored(self):
        response = self.fetch([MetadataResult(title='Original', artist='Someone', album='Right', confidence=0.9)])

        self.assertEqual(response.data['outcome'], 'applied')
        self.assertEqual(response.data['audio']['album'], 'Right')
        self.assertEqual(self.stored(), {'artist': 'Someone', 'album': 'Right'})


class ProviderTests(TrackFixtures, TestCase):
    def test_long_empty_search_has_finite_attempts(self):
        with mock.patch('requests.Session.get', return_value=mock.Mock(status_code=404)) as get:
            response = self.client.get(TRACK + 'lyrics/suggestions/', {'q': ' '.join(f'word{i}' for i in range(60))})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data['count'], 0)
            self.assertTrue(1 <= get.call_count <= 5)
            for call in get.call_args_list:
                self.assertFalse(call.kwargs['allow_redirects'])
                self.assertLessEqual(sum(call.kwargs['timeout']), 8)

    def test_oversize_inputs(self):
        with mock.patch('requests.Session.get', return_value=mock.Mock(status_code=404)) as get:
            for path, key in [('lyrics/suggestions/', 'q'), ('metadata/search/', 'title')]:
                self.assertEqual(self.client.get(TRACK + path, {key: 'x' * 1000}).status_code, 400)
            get.assert_not_called()

    def test_outage_is_not_empty(self):
        with mock.patch('requests.Session.get', side_effect=ConnectionError('offline')):
            self.assertEqual(self.client.get(TRACK + 'lyrics/suggestions/').status_code, 503)
            self.assertEqual(self.client.post(AUTO).status_code, 503)

    def test_late_details_never_apply(self):
        now = [0]

        def provider(*args, **kwargs):
            now[0] += 4.5
            row = {'id': 'recording', 'score': 100, 'title': 'Changed'}
            return mock.Mock(status_code=200, json=lambda: {'recordings': [row]} if now[0] < 5 else row)

        with mock.patch('audio.provider_budget.monotonic', side_effect=lambda: now[0]), \
                mock.patch.object(metadata_fetcher, '_rate_limit'), \
                mock.patch('requests.Session.get', side_effect=provider) as get:
            self.assertEqual(self.client.post(AUTO).status_code, 504)
            self.assertEqual(get.call_count, 2)
        self.track.refresh_from_db()
        self.assertEqual(self.track.title, 'Original')

    def test_late_lyrics_stop_fallbacks(self):
        now = [0]

        def slow(*args, **kwargs):
            now[0] += 3
            return mock.Mock(status_code=200, json=lambda: [])

        with mock.patch('audio.provider_budget.monotonic', side_effect=lambda: now[0]), \
                mock.patch('requests.Session.get', side_effect=slow) as get:
            response = self.client.get(TRACK + 'lyrics/suggestions/', {'q': 'one two three four'})
            self.assertEqual(response.status_code, 504)
            self.assertEqual(get.call_count, 3)

    def test_no_rate_limit_sleep_past_deadline(self):
        from audio.provider_budget import SearchBudget, ProviderTimeout

        budget = SearchBudget()
        with mock.patch.object(metadata_fetcher, '_last_request_time', time.monotonic()), \
                mock.patch.object(budget, 'remaining', return_value=0.1), \
                mock.patch('time.sleep') as sleep, mock.patch('requests.Session.get') as get:
            with self.assertRaises(ProviderTimeout):
                metadata_fetcher.get_recording_details('recording', budget=budget)
            sleep.assert_not_called()
            get.assert_not_called()
