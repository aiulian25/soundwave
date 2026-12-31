"""Lyrics endpoint multi-tenant isolation + robustness regression tests.

Codifies CODE_REVIEW_REPORT findings:
  - #1: the lyrics handlers looked up Audio by youtube_id with no owner filter, so a
        user could read/update/delete another tenant's lyrics, and — because
        Audio.unique_together = ('owner', 'youtube_id') — two users owning the same
        video made the un-scoped .get() raise MultipleObjectsReturned -> HTTP 500.
  - #6: LyricsViewSet.stats filtered on the `downloaded` @property (not a column) ->
        FieldError -> HTTP 500.

Run: python manage.py test audio --settings=config.settings_test
"""
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from celery import Task, current_app
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from user.models import Account
from audio.lyrics_service import clean_title_for_lyrics
from audio.models import Audio
from audio.models_lyrics import Lyrics, LyricsCache
from audio.serializers_lyrics import MAX_LRC_CHARACTERS, MAX_LYRICS_BATCH_SIZE
from audio.tasks_lyrics import (
    auto_fetch_lyrics,
    fetch_lyrics_batch,
    fetch_lyrics_for_audio,
    fetch_missing_lyrics_for_owner,
    refetch_failed_lyrics,
)


def _make_audio(owner, youtube_id, title):
    """Create a downloaded Audio row with all required (non-null) fields set."""
    return Audio.objects.create(
        owner=owner,
        youtube_id=youtube_id,
        title=title,
        channel_id='UC_test',
        channel_name='Test Channel',
        duration=180,
        file_path=f'Test Channel/{title}-{youtube_id}.m4a',
        file_size=1024,
        published_date=timezone.now(),
    )


class LyricsIsolationTests(TestCase):
    SHARED_YT = 'SHARED_YT_ID0'
    ALICE_ONLY_YT = 'ALICE_ONLY_YT0'
    ALICE_SECRET = 'ALICE_SECRET_LYRICS'
    BOB_SECRET = 'BOB_SECRET_LYRICS'

    @classmethod
    def setUpTestData(cls):
        cls.alice = Account.objects.create_user('alice', 'alice@test.local', 'Alicepw_2026!')
        cls.bob = Account.objects.create_user('bob', 'bob@test.local', 'Bobpw_2026!')

        # Alice-only track + lyrics (Bob has no Audio with this youtube_id).
        cls.alice_only = _make_audio(cls.alice, cls.ALICE_ONLY_YT, 'Alice Only')
        Lyrics.objects.create(
            audio=cls.alice_only, plain_lyrics=cls.ALICE_SECRET, fetch_attempted=True,
        )

        # The SAME youtube_id owned by BOTH users — allowed by the model, and the exact
        # case that made the un-scoped .get() raise MultipleObjectsReturned.
        cls.alice_shared = _make_audio(cls.alice, cls.SHARED_YT, 'Alice Shared')
        Lyrics.objects.create(
            audio=cls.alice_shared, plain_lyrics=cls.ALICE_SECRET, fetch_attempted=True,
        )
        cls.bob_shared = _make_audio(cls.bob, cls.SHARED_YT, 'Bob Shared')
        Lyrics.objects.create(
            audio=cls.bob_shared, plain_lyrics=cls.BOB_SECRET, fetch_attempted=True,
        )

    def setUp(self):
        # retrieve() triggers an async lyrics fetch when a track has none. All fixtures
        # above set fetch_attempted=True so that branch never runs, but patch the task
        # too so a test never depends on a Celery broker being available.
        patcher = mock.patch('audio.views_lyrics.fetch_lyrics_for_audio')
        patcher.start()
        self.addCleanup(patcher.stop)

    def client_for(self, user):
        client = APIClient()
        client.force_authenticate(user=user)
        return client

    # --- cross-tenant read/write/delete must 404, never leak --------------------
    def test_bob_cannot_read_alice_lyrics(self):
        resp = self.client_for(self.bob).get(f'/api/audio/{self.ALICE_ONLY_YT}/lyrics/')
        self.assertEqual(resp.status_code, 404)
        self.assertNotIn(self.ALICE_SECRET, resp.content.decode())

    def test_bob_cannot_update_alice_lyrics(self):
        resp = self.client_for(self.bob).put(
            f'/api/audio/{self.ALICE_ONLY_YT}/lyrics/',
            {'plain_lyrics': 'HACKED'}, format='json',
        )
        self.assertEqual(resp.status_code, 404)
        # Alice's lyrics untouched.
        self.assertEqual(
            Lyrics.objects.get(audio=self.alice_only).plain_lyrics, self.ALICE_SECRET,
        )

    def test_bob_cannot_delete_alice_lyrics(self):
        resp = self.client_for(self.bob).delete(f'/api/audio/{self.ALICE_ONLY_YT}/lyrics/')
        self.assertEqual(resp.status_code, 404)
        self.assertTrue(Lyrics.objects.filter(audio=self.alice_only).exists())

    def test_bob_cannot_download_alice_lyrics(self):
        resp = self.client_for(self.bob).get(f'/api/audio/{self.ALICE_ONLY_YT}/lyrics/download/')
        self.assertEqual(resp.status_code, 404)
        self.assertNotIn(self.ALICE_SECRET, resp.content.decode())

    # --- shared youtube_id: each user reads ONLY their own, and no 500 ----------
    def test_shared_youtube_id_no_500_each_sees_own(self):
        alice_resp = self.client_for(self.alice).get(f'/api/audio/{self.SHARED_YT}/lyrics/')
        self.assertEqual(alice_resp.status_code, 200)
        self.assertIn(self.ALICE_SECRET, alice_resp.content.decode())
        self.assertNotIn(self.BOB_SECRET, alice_resp.content.decode())

        bob_resp = self.client_for(self.bob).get(f'/api/audio/{self.SHARED_YT}/lyrics/')
        self.assertEqual(bob_resp.status_code, 200)
        self.assertIn(self.BOB_SECRET, bob_resp.content.decode())
        self.assertNotIn(self.ALICE_SECRET, bob_resp.content.decode())

    # --- positive control -------------------------------------------------------
    def test_owner_reads_own_lyrics(self):
        resp = self.client_for(self.alice).get(f'/api/audio/{self.ALICE_ONLY_YT}/lyrics/')
        self.assertEqual(resp.status_code, 200)
        self.assertIn(self.ALICE_SECRET, resp.content.decode())

    # --- stats endpoint must return 200 (regression for the `downloaded` FieldError)
    def test_lyrics_stats_ok(self):
        resp = self.client_for(self.alice).get('/api/audio/lyrics/stats/')
        self.assertEqual(resp.status_code, 200)
        self.assertIn('coverage_percentage', resp.data)


    def test_coverage_counts_each_available_owned_track_once(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(override_settings(MEDIA_ROOT=root))

        def stats():
            return self.client_for(self.alice).get('/api/audio/lyrics/stats/').data

        self.assertEqual(stats()['coverage_percentage'], 0)
        Lyrics.objects.filter(audio=self.alice_only).update(synced_lyrics='timed')
        instrumental = _make_audio(self.alice, 'instrumental', 'Instrumental')
        Lyrics.objects.create(audio=instrumental, is_instrumental=True)
        empty = _make_audio(self.alice, 'empty', 'Empty')
        fileless = _make_audio(self.alice, 'fileless', 'No file')
        Audio.objects.filter(pk=fileless.pk).update(file_path='')
        Lyrics.objects.create(audio=fileless, plain_lyrics='plain')
        for track in (self.alice_only, instrumental, empty, self.bob_shared):
            path = root / track.file_path
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b'a')
        result = stats()
        self.assertEqual(result['total_audio'], 3)
        self.assertEqual(result['coverage_percentage'], 66.7)
        for key in ('with_plain_lyrics', 'with_synced_lyrics', 'instrumental', 'total_lyrics_attempted'):
            self.assertEqual(result[key], 1, key)

    def test_cache_content_counts_positive_rows_once_even_after_repeated_access(self):
        admin = Account.objects.create_superuser('stats_admin', 'stats@example.test', 'Fixture_128!')
        client = self.client_for(admin)
        url = '/api/audio/lyrics-cache/stats/'
        self.assertEqual(client.get(url).data['hit_rate'], 0)
        for index, fields in enumerate((
            dict(plain_lyrics='plain', synced_lyrics='timed', access_count=50),
            dict(is_instrumental=True), dict(not_found=True), {},
        )):
            LyricsCache.objects.create(title=str(index), artist_name='A', duration=1, **fields)
        result = client.get(url).data
        self.assertEqual(result['hit_rate'], 50)
        self.assertEqual(result['content_percentage'], 50)


PROVIDER_LYRICS = {
    'synced_lyrics': '',
    'plain_lyrics': 'synthetic provider words',
    'instrumental': False,
    'language': 'en',
    'not_found': False,
    'source': 'lrclib',
}
PROVIDER = 'audio.lyrics_service.LyricsService.fetch_lyrics'
CAPTIONS = 'audio.captions_service.fetch_captions_lrc'
MANUAL_WORDS = 'typed by the owner'


class LyricsJobTestCase(TestCase):
    """Task bodies run for real; only the outbound lyrics provider is replaced."""

    SHARED_YT = 'JOB_SHARED_01'

    def setUp(self):
        self.alice = Account.objects.create_user('alice_job', 'alice_job@test.local', 'Alicepw_2026!')
        self.bob = Account.objects.create_user('bob_job', 'bob_job@test.local', 'Bobpw_2026!')
        self.alice_audio = _make_audio(self.alice, self.SHARED_YT, 'Alice Copy')
        self.bob_audio = _make_audio(self.bob, self.SHARED_YT, 'Bob Copy')
        for active_patch in (
            mock.patch(PROVIDER, return_value=dict(PROVIDER_LYRICS)),
            mock.patch(CAPTIONS, return_value=None),
            mock.patch('time.sleep'),
        ):
            active_patch.start()
            self.addCleanup(active_patch.stop)

    def client_for(self, user):
        client = APIClient()
        client.force_authenticate(user=user)
        return client

    def lyrics_of(self, audio):
        return Lyrics.objects.filter(audio=audio).first()


class LyricsTaskOwnershipTests(LyricsJobTestCase):
    def test_two_owners_of_one_video_each_get_their_own_lyrics(self):
        first = fetch_lyrics_for_audio(self.alice_audio.pk, self.alice.pk)
        self.assertEqual(first['status'], 'success')
        self.assertTrue(self.lyrics_of(self.alice_audio).has_lyrics)
        self.assertIsNone(self.lyrics_of(self.bob_audio))

        second = fetch_lyrics_for_audio(self.bob_audio.pk, self.bob.pk)
        self.assertEqual(second['status'], 'success')
        self.assertTrue(self.lyrics_of(self.bob_audio).has_lyrics)

    def test_foreign_audio_id_cannot_touch_the_victim(self):
        result = fetch_lyrics_for_audio(self.bob_audio.pk, self.alice.pk)
        self.assertEqual(result['status'], 'skipped')
        self.assertIsNone(self.lyrics_of(self.bob_audio))

    def test_track_deleted_before_execution_is_a_no_op_without_recreation(self):
        audio_id = self.alice_audio.pk
        Audio.objects.filter(pk=audio_id).delete()
        self.assertEqual(fetch_lyrics_for_audio(audio_id, self.alice.pk)['status'], 'skipped')
        self.assertFalse(Lyrics.objects.filter(audio_id=audio_id).exists())

    def test_owner_deleted_before_execution_is_a_no_op(self):
        audio_id, owner_id = self.alice_audio.pk, self.alice.pk
        self.alice.delete()
        self.assertEqual(fetch_lyrics_for_audio(audio_id, owner_id)['status'], 'skipped')
        self.assertEqual(
            fetch_lyrics_batch([audio_id], owner_id), {'success': 0, 'failed': 0, 'skipped': 1}
        )

    def test_suspended_owner_is_skipped(self):
        Account.objects.filter(pk=self.alice.pk).update(is_active=False)
        self.assertEqual(fetch_lyrics_for_audio(self.alice_audio.pk, self.alice.pk)['status'], 'skipped')
        self.assertEqual(fetch_missing_lyrics_for_owner(self.alice.pk), {'status': 'no_work', 'message': mock.ANY})
        self.assertIsNone(self.lyrics_of(self.alice_audio))

    def test_scheduled_retry_skips_a_suspended_owner(self):
        retry_due = timezone.now() - timedelta(days=30)
        for audio in (self.alice_audio, self.bob_audio):
            Lyrics.objects.create(audio=audio, fetch_attempted=True, fetch_attempts=1)
        Lyrics.objects.update(fetched_date=retry_due)
        Account.objects.filter(pk=self.alice.pk).update(is_active=False)
        refetch_failed_lyrics(days_old=7)
        self.assertFalse(self.lyrics_of(self.alice_audio).has_lyrics)
        self.assertTrue(self.lyrics_of(self.bob_audio).has_lyrics)

    def test_worker_reports_attempt_instead_of_retained_text(self):
        Lyrics.objects.create(audio=self.alice_audio, plain_lyrics='retained')
        for response, expected in (({'not_found': True}, 'miss'), ({'error': 'provider unavailable'}, 'error')):
            with mock.patch(PROVIDER, return_value=response):
                result = fetch_lyrics_for_audio(self.alice_audio.pk, self.alice.pk, force=True)
                self.assertEqual(result['status'], expected)
                self.assertEqual(self.lyrics_of(self.alice_audio).plain_lyrics, 'retained')
                Lyrics.objects.filter(audio=self.bob_audio).update(fetched_date=timezone.now() - timedelta(days=2))
                batch = fetch_lyrics_batch([self.bob_audio.pk], self.bob.pk)
                self.assertEqual((batch['success'], batch['failed'], batch[expected]), (0, 1, 1))

    def test_batch_only_touches_the_named_owner(self):
        results = fetch_lyrics_batch([self.alice_audio.pk, self.bob_audio.pk], self.alice.pk)
        self.assertEqual(results, {'success': 1, 'failed': 0, 'skipped': 1})
        self.assertIsNone(self.lyrics_of(self.bob_audio))

    def test_owner_missing_job_leaves_other_owners_alone(self):
        fetch_missing_lyrics_for_owner(self.alice.pk)
        self.assertTrue(self.lyrics_of(self.alice_audio).has_lyrics)
        self.assertIsNone(self.lyrics_of(self.bob_audio))

    def test_scheduled_job_still_covers_every_active_owner(self):
        results = auto_fetch_lyrics(limit=10)
        self.assertEqual(results['success'], 2)
        self.assertTrue(self.lyrics_of(self.alice_audio).has_lyrics)
        self.assertTrue(self.lyrics_of(self.bob_audio).has_lyrics)

    @override_settings(AUTO_FETCH_LYRICS=False)
    def test_scheduled_jobs_ask_no_provider_when_automatic_lyrics_are_off(self):
        """Both scheduled jobs contact LRCLIB on their own; an operator can turn that off (SW-124)."""
        retry_due = timezone.now() - timedelta(days=30)
        Lyrics.objects.create(audio=self.bob_audio, fetch_attempted=True, fetch_attempts=1)
        Lyrics.objects.update(fetched_date=retry_due)

        auto_fetch_lyrics(limit=10)
        refetch_failed_lyrics(days_old=7)

        self.assertIsNone(self.lyrics_of(self.alice_audio))
        self.assertFalse(self.lyrics_of(self.bob_audio).has_lyrics)

    @override_settings(AUTO_FETCH_LYRICS=False)
    def test_a_person_asking_for_lyrics_still_gets_them_with_automatic_lyrics_off(self):
        fetch_missing_lyrics_for_owner(self.alice.pk)

        self.assertTrue(self.lyrics_of(self.alice_audio).has_lyrics)

    def test_old_global_task_names_are_gone(self):
        current_app.loader.import_default_modules()
        self.assertNotIn('audio.fetch_lyrics_for_audio', current_app.tasks)
        self.assertNotIn('audio.fetch_lyrics_batch', current_app.tasks)
        self.assertIn('audio.fetch_lyrics_for_owned_audio', current_app.tasks)
        self.assertIn('audio.fetch_lyrics_batch_for_owner', current_app.tasks)
        self.assertIn('audio.fetch_missing_lyrics_for_owner', current_app.tasks)


class ExistingLyricsPrecedenceTests(LyricsJobTestCase):
    def setUp(self):
        super().setUp()
        Lyrics.objects.create(
            audio=self.alice_audio, plain_lyrics=MANUAL_WORDS, source='manual', fetch_attempted=True
        )

    def test_background_fetch_keeps_lyrics_set_by_hand(self):
        fetch_lyrics_for_audio(self.alice_audio.pk, self.alice.pk)
        auto_fetch_lyrics(limit=10)
        fetch_missing_lyrics_for_owner(self.alice.pk)
        fetch_lyrics_batch([self.alice_audio.pk], self.alice.pk)
        lyrics = self.lyrics_of(self.alice_audio)
        self.assertEqual((lyrics.plain_lyrics, lyrics.source), (MANUAL_WORDS, 'manual'))

    def test_background_fetch_keeps_a_track_marked_instrumental(self):
        Lyrics.objects.create(audio=self.bob_audio, is_instrumental=True, source='manual', fetch_attempted=True)
        fetch_lyrics_for_audio(self.bob_audio.pk, self.bob.pk)
        lyrics = self.lyrics_of(self.bob_audio)
        self.assertTrue(lyrics.is_instrumental)
        self.assertFalse(lyrics.has_lyrics)

    def test_explicit_force_still_replaces(self):
        fetch_lyrics_for_audio(self.alice_audio.pk, self.alice.pk, force=True)
        self.assertEqual(self.lyrics_of(self.alice_audio).plain_lyrics, PROVIDER_LYRICS['plain_lyrics'])

    def test_tracks_with_lyrics_do_not_use_up_the_scheduled_limit(self):
        Lyrics.objects.all().delete()
        first_in_line, waiting = Audio.objects.all()[:2]
        Lyrics.objects.create(audio=first_in_line, plain_lyrics=MANUAL_WORDS, fetch_attempted=True)
        auto_fetch_lyrics(limit=1)
        self.assertTrue(self.lyrics_of(waiting).has_lyrics)


class LyricsPublicationTests(LyricsJobTestCase):
    def setUp(self):
        super().setUp()
        self.client = self.client_for(self.alice)
        self.url = f'/api/audio/{self.SHARED_YT}/lyrics/'

    def fetch(self):
        return self.client.post(self.url + 'fetch/', {'force': True}, format='json')

    def test_upload_wins_over_a_late_provider_miss(self):
        def upload(**kwargs):
            file = SimpleUploadedFile('owner.lrc', b'[la:ro]\n[00:01.00]Owner text')
            uploads.append(self.client.post(self.url + 'upload/', {'lrc_file': file}, format='multipart'))
            return {'not_found': True}

        uploads = []
        with mock.patch(PROVIDER, side_effect=upload):
            fetch_lyrics_for_audio(self.alice_audio.pk, self.alice.pk)

        self.assertEqual([response.status_code for response in uploads], [200])
        self.assertEqual(self.client.get(self.url).json(), uploads[0].json())

    def test_plain_only_edit_survives_even_without_a_timestamp_or_timing_change(self):
        def edit(**kwargs):
            Lyrics.objects.filter(audio=self.alice_audio).update(plain_lyrics=MANUAL_WORDS)
            return PROVIDER_LYRICS

        with mock.patch(PROVIDER, side_effect=edit):
            response = self.fetch()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['plain_lyrics'], MANUAL_WORDS)
        self.assertEqual(self.lyrics_of(self.alice_audio).plain_lyrics, MANUAL_WORDS)

    def test_cached_hit_cannot_replace_a_manual_instrumental_mark(self):
        cached = LyricsCache.objects.create(
            title=self.alice_audio.title, artist_name=self.alice_audio.channel_name,
            duration=self.alice_audio.duration, plain_lyrics='cached words',
        )

        def edit(*args):
            self.client.put(self.url, {'is_instrumental': True}, format='json')
            return clean_title_for_lyrics(*args)

        with mock.patch('audio.lyrics_service.clean_title_for_lyrics', side_effect=edit), mock.patch(PROVIDER) as provider:
            fetch_lyrics_for_audio(self.alice_audio.pk, self.alice.pk)
        provider.assert_not_called()
        cached.refresh_from_db()
        self.assertEqual(cached.access_count, 1)
        current = self.lyrics_of(self.alice_audio)
        self.assertEqual((current.source, current.is_instrumental, current.plain_lyrics), ('manual', True, ''))

    def test_provider_exception_after_a_suggestion_cannot_save_the_old_row(self):
        def fail(**kwargs):
            choices.append(self.client.post(self.url + 'apply/', {'plain_lyrics': MANUAL_WORDS}, format='json'))
            raise TimeoutError('synthetic timeout')

        choices = []
        with mock.patch(PROVIDER, side_effect=fail):
            response = self.fetch()
        self.assertEqual(choices[0].status_code, 200)
        self.assertEqual(response.json(), choices[0].json())
        self.assertEqual(self.client.get(self.url).json(), choices[0].json())

    def test_cache_write_failure_after_an_edit_cannot_overwrite_it(self):
        def fail(**kwargs):
            Lyrics.objects.filter(audio=self.alice_audio).update(plain_lyrics=MANUAL_WORDS, source='manual')
            raise DatabaseError('synthetic cache failure')

        with mock.patch.object(LyricsCache.objects, 'update_or_create', side_effect=fail):
            response = self.fetch()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['plain_lyrics'], MANUAL_WORDS)
        self.assertEqual(self.lyrics_of(self.alice_audio).source, 'manual')

    def test_failed_explicit_replacements_preserve_upload_and_original_timing(self):
        Lyrics.objects.create(
            audio=self.alice_audio, synced_lyrics='[00:02.00]Owner', plain_lyrics='Owner',
            original_synced_lyrics='[00:01.00]Owner', source='upload', uploaded_filename='owner.lrc',
            language='ro', fetch_attempted=True,
        )
        for result in ({'not_found': True}, {'plain_lyrics': '  '}, {'not_found': False}, TimeoutError('synthetic timeout')):
            with self.subTest(result=result), mock.patch(PROVIDER, side_effect=[result]):
                response = self.fetch()
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()['synced_lyrics'], '[00:02.00]Owner')
                row = self.lyrics_of(self.alice_audio)
                self.assertEqual((row.plain_lyrics, row.language, row.source), ('Owner', 'ro', 'upload'))
                self.assertEqual((row.uploaded_filename, row.original_synced_lyrics), ('owner.lrc', '[00:01.00]Owner'))

    def test_successful_explicit_replacement_returns_the_new_lyrics(self):
        Lyrics.objects.create(
            audio=self.alice_audio, synced_lyrics='[00:02.00]Owner', original_synced_lyrics='[00:01.00]Owner',
            uploaded_filename='owner.lrc', source='upload', fetch_attempted=True,
        )
        response = self.fetch()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), self.client.get(self.url).json())
        self.assertEqual(response.json()['plain_lyrics'], PROVIDER_LYRICS['plain_lyrics'])
        self.assertEqual(response.json()['source'], 'lrclib')
        self.assertEqual(response.json()['original_synced_lyrics'], '')
        self.assertEqual(response.json()['uploaded_filename'], '')

    def test_recreating_identical_lyrics_does_not_restore_replacement_permission(self):
        Lyrics.objects.create(audio=self.alice_audio, plain_lyrics=MANUAL_WORDS)
        Lyrics.objects.update(fetched_date=timezone.now() - timedelta(days=1))

        def recreate(**kwargs):
            Lyrics.objects.filter(audio=self.alice_audio).delete()
            Lyrics.objects.create(audio=self.alice_audio, plain_lyrics=MANUAL_WORDS)
            return PROVIDER_LYRICS

        with mock.patch(PROVIDER, side_effect=recreate):
            response = self.fetch()
        self.assertEqual(response.json()['plain_lyrics'], MANUAL_WORDS)
        self.assertEqual(self.lyrics_of(self.alice_audio).fetch_attempts, 0)

    def test_delete_during_fetch_stays_deleted_and_returns_no_cacheable_lyrics(self):
        def remove(**kwargs):
            deletes.append(self.client.delete(self.url).status_code)
            return PROVIDER_LYRICS

        deletes = []
        with mock.patch(PROVIDER, side_effect=remove):
            response = self.fetch()
        self.assertEqual(deletes, [204])
        self.assertIsNone(self.lyrics_of(self.alice_audio))
        self.assertEqual(response.status_code, 404)

    def test_transfer_during_fetch_does_not_disclose_or_modify_the_new_owners_copy(self):
        self.bob_audio.delete()

        def transfer(**kwargs):
            Audio.objects.filter(pk=self.alice_audio.pk).update(owner=self.bob)
            Lyrics.objects.filter(audio=self.alice_audio).update(plain_lyrics='private to Bob')
            return PROVIDER_LYRICS

        with mock.patch(PROVIDER, side_effect=transfer):
            response = self.fetch()
        self.assertEqual(response.status_code, 404)
        self.assertNotIn('private to Bob', response.content.decode())
        self.assertEqual(self.lyrics_of(self.alice_audio).plain_lyrics, 'private to Bob')

    def test_suspension_during_provider_call_skips_publication(self):
        def suspend(**kwargs):
            Account.objects.filter(pk=self.alice.pk).update(is_active=False)
            return PROVIDER_LYRICS

        with mock.patch(PROVIDER, side_effect=suspend):
            result = fetch_lyrics_for_audio(self.alice_audio.pk, self.alice.pk)
        self.assertEqual(result['status'], 'skipped')
        self.assertFalse(self.lyrics_of(self.alice_audio).fetch_attempted)

    def test_weekly_retry_can_go_beyond_three_attempts_but_cannot_replace_a_later_edit(self):
        due = timezone.now() - timedelta(days=10)
        for index, audio in enumerate((self.alice_audio, self.bob_audio)):
            row = Lyrics.objects.create(audio=audio, fetch_attempted=True, fetch_attempts=4)
            Lyrics.objects.filter(pk=row.pk).update(fetched_date=due - timedelta(days=index))

        def edit_next_track(**kwargs):
            Lyrics.objects.filter(audio=self.bob_audio).update(plain_lyrics=MANUAL_WORDS, source='manual')
            return PROVIDER_LYRICS

        with mock.patch(PROVIDER, side_effect=edit_next_track) as provider:
            refetch_failed_lyrics()

        self.assertEqual(self.lyrics_of(self.alice_audio).fetch_attempts, 5)
        self.assertEqual(self.lyrics_of(self.alice_audio).plain_lyrics, PROVIDER_LYRICS['plain_lyrics'])
        self.assertEqual(self.lyrics_of(self.bob_audio).plain_lyrics, MANUAL_WORDS)
        provider.assert_called_once()

    def test_scheduled_batches_do_not_recreate_a_deleted_selection(self):
        for task in (auto_fetch_lyrics, refetch_failed_lyrics):
            with self.subTest(task=task.name):
                Lyrics.objects.all().delete()
                for index, audio in enumerate((self.alice_audio, self.bob_audio)):
                    row = Lyrics.objects.create(audio=audio, fetch_attempted=True, fetch_attempts=1)
                    Lyrics.objects.filter(pk=row.pk).update(fetched_date=timezone.now() - timedelta(days=10 + index))
                Audio.objects.filter(pk=self.bob_audio.pk).update(published_date=timezone.now() - timedelta(days=1))

                def delete_next_track(**kwargs):
                    Lyrics.objects.filter(audio=self.bob_audio).delete()
                    return PROVIDER_LYRICS

                with mock.patch(PROVIDER, side_effect=delete_next_track) as provider:
                    task()
                self.assertIsNone(self.lyrics_of(self.bob_audio))
                provider.assert_called_once()

    def test_untried_batch_track_uploaded_then_deleted_while_first_lookup_runs(self):
        Audio.objects.filter(pk=self.bob_audio.pk).update(published_date=timezone.now() - timedelta(days=1))

        def replace_then_remove(**kwargs):
            Lyrics.objects.update_or_create(audio=self.bob_audio, defaults={'plain_lyrics': MANUAL_WORDS})
            Lyrics.objects.filter(audio=self.bob_audio).delete()
            return PROVIDER_LYRICS

        with mock.patch(PROVIDER, side_effect=replace_then_remove) as provider:
            auto_fetch_lyrics()
        self.assertIsNone(self.lyrics_of(self.bob_audio))
        provider.assert_called_once()


class LyricsDispatchTests(LyricsJobTestCase):
    def setUp(self):
        super().setUp()
        root = self.enterContext(TemporaryDirectory())
        self.enterContext(override_settings(MEDIA_ROOT=root))
        for track in (self.alice_audio, self.bob_audio):
            path = Path(root) / track.file_path
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b'present')

    BATCH_URL = '/api/audio/lyrics/fetch_batch/'
    MISSING_URL = '/api/audio/lyrics/fetch_all_missing/'
    CLEANUP_URL = '/api/audio/lyrics-cache/cleanup/'

    def test_delivery_after_delete_skips_the_track_but_fresh_player_requests_work(self):
        client = self.client_for(self.alice)
        track = f'/api/audio/{self.SHARED_YT}/'
        with mock.patch('audio.views_lyrics.fetch_lyrics_for_audio.delay') as queued:
            self.assertEqual(client.get(track + 'lyrics/').status_code, 200)
        self.assertEqual(client.delete(track + 'lyrics/').status_code, 204)
        with mock.patch(PROVIDER, return_value=PROVIDER_LYRICS) as provider:
            outcome = fetch_lyrics_for_audio.apply(args=queued.call_args.args, throw=True).get()
        self.assertEqual(outcome['status'], 'skipped')
        provider.assert_not_called()
        self.assertIsNone(self.lyrics_of(self.alice_audio))

        with mock.patch('audio.tasks_lyrics.fetch_lyrics_for_audio.delay') as fresh:
            self.assertEqual(client.get(track + 'player/').status_code, 200)
        outcome = fetch_lyrics_for_audio.apply(args=fresh.call_args.args, throw=True).get()
        self.assertEqual(outcome['status'], 'success')
        self.assertTrue(self.lyrics_of(self.alice_audio).has_lyrics)

    def test_delayed_batch_only_fills_rows_that_survived_dispatch(self):
        other = _make_audio(self.alice, 'SECOND_TRACK', 'Next track')
        Lyrics.objects.create(audio=self.alice_audio, plain_lyrics=MANUAL_WORDS)
        client = self.client_for(self.alice)
        with mock.patch('audio.views_lyrics.fetch_lyrics_batch.delay') as queued:
            response = client.post(self.BATCH_URL, {'youtube_ids': [self.SHARED_YT, other.youtube_id]}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(client.delete(f'/api/audio/{self.SHARED_YT}/lyrics/').status_code, 204)
        result = fetch_lyrics_batch.apply(args=queued.call_args.args, throw=True).get()
        self.assertEqual(result, {'success': 1, 'failed': 0, 'skipped': 1})
        self.assertIsNone(self.lyrics_of(self.alice_audio))
        self.assertTrue(self.lyrics_of(other).has_lyrics)

    def test_queued_force_only_replaces_the_version_requested(self):
        row = Lyrics.objects.create(audio=self.alice_audio, plain_lyrics=MANUAL_WORDS, source='manual')
        args = (self.alice_audio.pk, self.alice.pk)

        def queue():
            with mock.patch.object(Task, 'apply_async') as send:
                fetch_lyrics_for_audio.delay(*args, force=True)
            headers = send.call_args.kwargs['headers']
            self.assertNotIn(MANUAL_WORDS, str(headers))
            return headers

        def deliver(headers):
            return fetch_lyrics_for_audio.apply(args=args, kwargs={'force': True}, headers=headers, throw=True).get()

        stale = queue()
        Lyrics.objects.filter(pk=row.pk).update(plain_lyrics='edited')
        self.assertEqual(deliver(stale)['status'], 'skipped')
        self.assertEqual(deliver({})['status'], 'skipped')
        self.assertEqual(self.lyrics_of(self.alice_audio).plain_lyrics, 'edited')
        self.assertEqual(deliver(queue())['status'], 'success')
        self.assertEqual(self.lyrics_of(self.alice_audio).plain_lyrics, PROVIDER_LYRICS['plain_lyrics'])

    def test_opening_lyrics_queues_the_requesters_own_row(self):
        with mock.patch('audio.views_lyrics.fetch_lyrics_for_audio.delay') as delay:
            response = self.client_for(self.bob).get(f'/api/audio/{self.SHARED_YT}/lyrics/')
        self.assertEqual(response.status_code, 200)
        delay.assert_called_once_with(self.bob_audio.pk, self.bob.pk)

    def test_opening_the_player_queues_the_requesters_own_row(self):
        with mock.patch('audio.tasks_lyrics.fetch_lyrics_for_audio.delay') as delay:
            response = self.client_for(self.bob).get(f'/api/audio/{self.SHARED_YT}/player/')
        self.assertEqual(response.status_code, 200)
        delay.assert_called_once_with(self.bob_audio.pk, self.bob.pk)

    def test_batch_drops_foreign_and_unknown_ids_alike(self):
        foreign = _make_audio(self.bob, 'JOB_BOB_ONLY1', 'Bob Only')
        with mock.patch('audio.views_lyrics.fetch_lyrics_batch.delay') as delay:
            response = self.client_for(self.alice).post(
                self.BATCH_URL,
                {'youtube_ids': [self.SHARED_YT, foreign.youtube_id, 'JOB_UNKNOWN_1']},
                format='json',
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['youtube_ids'], [self.SHARED_YT])
        delay.assert_called_once_with([self.alice_audio.pk], self.alice.pk)

    def test_batch_input_is_bounded(self):
        cases = {
            'too many': ['x'] * (MAX_LYRICS_BATCH_SIZE + 1),
            'empty': [],
            'not a list': 'JOB_SHARED_01',
            'oversized id': ['x' * 51],
        }
        with mock.patch('audio.views_lyrics.fetch_lyrics_batch.delay') as delay:
            for label, youtube_ids in cases.items():
                with self.subTest(label):
                    response = self.client_for(self.alice).post(
                        self.BATCH_URL, {'youtube_ids': youtube_ids}, format='json'
                    )
                    self.assertEqual(response.status_code, 400)
        delay.assert_not_called()

    def test_fetch_all_missing_is_scoped_and_bounded(self):
        with mock.patch('audio.views_lyrics.fetch_missing_lyrics_for_owner.delay') as delay:
            delay.return_value.id = 'synthetic-task-id'
            accepted = self.client_for(self.alice).post(self.MISSING_URL, {'limit': 5}, format='json')
            refused = [
                self.client_for(self.alice).post(self.MISSING_URL, {'limit': limit}, format='json')
                for limit in (0, 100000, 'many')
            ]
        self.assertEqual(accepted.status_code, 200)
        delay.assert_called_once_with(self.alice.pk, limit=5)
        self.assertEqual([response.status_code for response in refused], [400, 400, 400])

    def test_regular_user_cannot_clean_the_shared_cache(self):
        LyricsCache.objects.create(title='T', artist_name='A', duration=1, not_found=True)
        with mock.patch('audio.views_lyrics.cleanup_lyrics_cache.delay') as delay:
            response = self.client_for(self.alice).post(self.CLEANUP_URL, {'days_old': 1}, format='json')
        self.assertEqual(response.status_code, 403)
        delay.assert_not_called()

    def test_admin_cleans_the_cache_within_bounds(self):
        admin = Account.objects.create_superuser('admin_job', 'admin_job@test.local', 'Adminpw_2026!')
        with mock.patch('audio.views_lyrics.cleanup_lyrics_cache.delay') as delay:
            delay.return_value.id = 'synthetic-task-id'
            accepted = self.client_for(admin).post(self.CLEANUP_URL, {'days_old': 7}, format='json')
            refused = self.client_for(admin).post(self.CLEANUP_URL, {'days_old': 0}, format='json')
        self.assertEqual(accepted.status_code, 200)
        delay.assert_called_once_with(days_old=7)
        self.assertEqual(refused.status_code, 400)

    def test_regular_user_cannot_read_what_others_looked_up(self):
        """The cache holds every user's lookups, so reading it is instance maintenance (SW-106)."""
        entry = LyricsCache.objects.create(title='Private Taste', artist_name='A', duration=1, not_found=True)
        reader = self.client_for(self.alice)

        for path in ('/api/audio/lyrics-cache/', f'/api/audio/lyrics-cache/{entry.pk}/', '/api/audio/lyrics-cache/stats/'):
            with self.subTest(path):
                response = reader.get(path)

                self.assertEqual(response.status_code, 403)
                self.assertNotIn('Private Taste', response.content.decode())

    def test_admin_reads_the_cache(self):
        LyricsCache.objects.create(title='Private Taste', artist_name='A', duration=1, not_found=True)
        admin = Account.objects.create_superuser('admin_reader', 'admin_reader@test.local', 'Adminpw_2026!')

        response = self.client_for(admin).get('/api/audio/lyrics-cache/')

        self.assertEqual(response.status_code, 200)
        self.assertIn('Private Taste', response.content.decode())



class LyricsWriteValidationTests(TestCase):
    """Both hand-written lyrics paths used to store whatever arrived (SW-107)."""

    TRACK_ID = 'VALIDATE_YT_0'

    @classmethod
    def setUpTestData(cls):
        cls.owner = Account.objects.create_user('lyric_writer', 'writer@test.local', 'Writerpw_2026!')
        cls.audio = _make_audio(cls.owner, cls.TRACK_ID, 'Validated')

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(user=self.owner)

    def _apply(self, **suggestion):
        return self.client.post(f'/api/audio/{self.TRACK_ID}/lyrics/apply/', suggestion, format='json')

    def _stored(self):
        return Lyrics.objects.get(audio=self.audio)

    def test_manual_routes_share_limits_and_keep_omitted_fields(self):
        for prefix in ('/api/audio/', '/api/v1/audio/'):
            for route in (f'{self.TRACK_ID}/lyrics/', f'lyrics/{self.TRACK_ID}/', f'lyrics/{self.TRACK_ID}/update_lyrics/'):
                with self.subTest(url=prefix + route):
                    url = prefix + route
                    Lyrics.objects.filter(audio=self.audio).delete()
                    for invalid in ({'plain_lyrics': 'x' * (MAX_LRC_CHARACTERS + 1)}, {'source': 'upload'},
                                    {'language': 'x' * 11}, {'plain_lyrics': 13}):
                        self.assertEqual(self.client.put(url, invalid, format='json').status_code, 400)
                        self.assertFalse(Lyrics.objects.filter(audio=self.audio).exists())
                    self.assertEqual(self.client.put(url, {'is_instrumental': True}, format='json').status_code, 200)
                    edit = {'language': 'en', 'source': 'upload', 'uploaded_filename': 'fake.lrc'}
                    result = self.client.patch(url, edit, format='json')
                    self.assertEqual(result.status_code, 200)
                    row = self._stored()
                    self.assertEqual((row.language, row.is_instrumental, row.source, row.uploaded_filename),
                                     ('en', True, 'manual', ''))

    def test_empty_replacements_and_invalid_uploads_preserve_the_existing_row(self):
        Lyrics.objects.create(audio=self.audio, plain_lyrics='fixture', synced_lyrics='[00:01]fixture',
                              uploaded_filename='first.lrc', source='upload', original_synced_lyrics='[00:02]fixture')
        before = Lyrics.objects.values().get()
        for data in ({}, {'plain_lyrics': '  ', 'synced_lyrics': None}, {'plain_lyrics': 12}):
            self.assertEqual(self._apply(**data).status_code, 400)
        for payload in (b'[00:05.00]  ', b'[lang:abcdefghijk]\n[00:01]a', b'[00:01]a\x00'):
            upload = SimpleUploadedFile('invalid.lrc', payload)
            response = self.client.post(f'/api/audio/{self.TRACK_ID}/lyrics/upload/', {'lrc_file': upload})
            self.assertEqual(response.status_code, 400)
        self.assertEqual(Lyrics.objects.values().get(), before)
        self.assertEqual(self._apply(instrumental=True, plain_lyrics=None, synced_lyrics=None).status_code, 200)
        row = self._stored()
        self.assertTrue(row.is_instrumental)
        self.assertEqual((row.uploaded_filename, row.original_synced_lyrics, row.plain_lyrics), ('', '', ''))

    def test_a_suggestion_with_long_names_is_applied_with_a_source_that_fits(self):
        response = self._apply(plain_lyrics='la la', track_name='T' * 60, artist_name='A' * 60)

        self.assertEqual(response.status_code, 200)
        source_limit = Lyrics._meta.get_field('source').max_length
        self.assertEqual(len(self._stored().source), source_limit)
        self.assertTrue(self._stored().source.startswith('lrclib (manual: TTT'))

    def test_a_suggestion_the_provider_left_partly_empty_is_applied(self):
        response = self._apply(synced_lyrics=None, plain_lyrics='la la', language=None, track_name='Song')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._stored().synced_lyrics, '')
        self.assertEqual(self._stored().language, '')
        self.assertEqual(self._stored().plain_lyrics, 'la la')

    def test_a_suggestion_of_the_wrong_shape_is_refused(self):
        malformed = (
            {'language': 'x' * 30},
            {'plain_lyrics': {'nested': 'object'}},
            {'instrumental': 'perhaps'},
            {'synced_lyrics': 'x' * (MAX_LRC_CHARACTERS + 1)},
        )
        for suggestion in malformed:
            with self.subTest(list(suggestion)):
                self.assertEqual(self._apply(**suggestion).status_code, 400)

        self.assertFalse(Lyrics.objects.filter(audio=self.audio).exclude(plain_lyrics='').exists())

    def test_an_oversized_manual_update_is_refused(self):
        for field in ('plain_lyrics', 'synced_lyrics'):
            with self.subTest(field):
                response = self.client.put(
                    f'/api/audio/{self.TRACK_ID}/lyrics/', {field: 'x' * (MAX_LRC_CHARACTERS + 1)}, format='json',
                )

                self.assertEqual(response.status_code, 400)

    def test_a_manual_update_within_the_limit_is_stored(self):
        response = self.client.put(
            f'/api/audio/{self.TRACK_ID}/lyrics/', {'plain_lyrics': 'short and fine'}, format='json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._stored().plain_lyrics, 'short and fine')
        self.assertEqual(self._stored().source, 'manual')


class MetadataProvidersUseEncryptionTests(SimpleTestCase):
    """Both clients put their API key in the address, so the address must not travel in clear (SW-124)."""

    def test_no_provider_address_is_plain_http(self):
        import inspect

        from audio import fanart_client, lastfm_client

        for client in (fanart_client, lastfm_client):
            with self.subTest(client.__name__):
                self.assertNotIn("'http://", inspect.getsource(client))
                self.assertNotIn('"http://', inspect.getsource(client))
