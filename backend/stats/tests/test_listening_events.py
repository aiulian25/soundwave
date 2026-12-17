"""SW-016: one play is one event, however many times it is delivered.

Run: python manage.py test stats --settings=config.settings_test
"""
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone as dt_timezone
from unittest.mock import patch

from django.db import connection, connections
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from audio.metadata_fetcher import MetadataResult, metadata_fetcher
from audio.models import Audio, AudioProgress
from stats.achievements import AchievementService
from stats.models import Achievement, ListeningHistory, ListeningStreak
from user.models import Account

RECORD_URL = '/api/stats/record/'


def _track(owner, youtube_id='LISTEN_1'):
    return Audio.objects.create(
        owner=owner, youtube_id=youtube_id, title='A Track', channel_id='UC', channel_name='Chan',
        duration=180, file_path=f'{youtube_id}.m4a', file_size=1, published_date=timezone.now(),
    )


def _event(**fields):
    return {'youtube_id': 'LISTEN_1', 'duration_listened': 20, 'completed': False, **fields}


class ListeningEventTests(TestCase):
    def setUp(self):
        self.owner = Account.objects.create_user('listen_u', 'listen_u@test.local', 'Listenpw_2026!')
        self.track = _track(self.owner)
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def _post(self, **fields):
        return self.client.post(RECORD_URL, _event(**fields), format='json')

    def _play_count(self):
        self.track.refresh_from_db()
        return self.track.play_count

    def test_history_keeps_listening_time_but_replays_the_current_track(self):
        self.assertEqual(self._post().status_code, 201)
        stranger = Account.objects.create_user('other_listener', 'other@example.test')
        _track(stranger)  # Same YouTube ID, different library.
        Audio.objects.filter(pk=self.track.pk).update(duration=300, is_favorite=True)

        entry, = self.client.get('/api/stats/history/').data['results']
        self.assertEqual(entry['audio_id'], self.track.pk)
        self.assertEqual(entry['duration_listened'], 20)
        self.assertEqual(entry['duration'], 300)
        self.assertIs(entry['is_favorite'], True)

    def test_retry_of_one_event_counts_once(self):
        event_id = str(uuid.uuid4())

        first = self._post(event_id=event_id)
        retry = self._post(event_id=event_id)

        self.assertEqual((first.status_code, retry.status_code), (201, 200))
        self.assertEqual(first.data['id'], retry.data['id'])
        self.assertEqual(ListeningHistory.objects.count(), 1)
        self.assertEqual(self._play_count(), 1)

    def test_two_real_plays_count_twice(self):
        self._post(event_id=str(uuid.uuid4()))
        self._post(event_id=str(uuid.uuid4()))

        self.assertEqual(ListeningHistory.objects.count(), 2)
        self.assertEqual(self._play_count(), 2)

    def test_event_ids_belong_to_one_account(self):
        stranger = Account.objects.create_user('listen_s', 'listen_s@test.local', 'Listenpw_2026!')
        _track(stranger)
        event_id = str(uuid.uuid4())
        client = APIClient()
        client.force_authenticate(stranger)

        self._post(event_id=event_id)
        response = client.post(RECORD_URL, _event(event_id=event_id), format='json')

        self.assertEqual(response.status_code, 201)
        self.assertEqual(ListeningHistory.objects.filter(event_id=event_id).count(), 2)

    def test_older_clients_without_an_id_still_record(self):
        self.assertEqual(self._post().status_code, 201)
        self.assertEqual(self._post().status_code, 201)

        self.assertEqual(self._play_count(), 2)

    def test_offline_play_keeps_its_time_and_received_time_is_separate(self):
        three_days_ago = timezone.now() - timedelta(days=3)

        self._post(event_id=str(uuid.uuid4()), occurred_at=three_days_ago.isoformat())

        entry = ListeningHistory.objects.get()
        self.assertEqual(entry.listened_at, three_days_ago)
        self.assertGreater(entry.received_at, three_days_ago + timedelta(days=2))

    def test_a_clock_ahead_cannot_record_the_future(self):
        self._post(occurred_at=(timezone.now() + timedelta(days=30)).isoformat())

        self.assertLessEqual(ListeningHistory.objects.get().listened_at, timezone.now())

    def test_late_delivery_does_not_move_last_played_backwards(self):
        recent = timezone.now() - timedelta(hours=1)
        self._post(occurred_at=recent.isoformat())
        self._post(occurred_at=(recent - timedelta(days=3)).isoformat())

        self.track.refresh_from_db()
        self.assertEqual(self.track.last_played, recent)

    def test_first_delivery_sets_last_played_when_there_was_none(self):
        moment = timezone.now() - timedelta(days=1)

        self._post(occurred_at=moment.isoformat())

        self.track.refresh_from_db()
        self.assertEqual(self.track.last_played, moment)

    def test_invalid_events_are_rejected_without_counting(self):
        cases = [
            {'duration_listened': 'long'},
            {'duration_listened': -1},
            {'duration_listened': 10 ** 7},
            {'event_id': 'not-a-uuid'},
            {'occurred_at': 'yesterday'},
            {'completed': 'perhaps'},
        ]
        for fields in cases:
            with self.subTest(fields=fields):
                self.assertEqual(self._post(**fields).status_code, 400)
        self.assertEqual(self._play_count(), 0)
        self.assertEqual(ListeningHistory.objects.count(), 0)

    def test_unknown_track_is_not_found(self):
        self.assertEqual(self._post(youtube_id='NOPE').status_code, 404)

    def test_another_accounts_track_cannot_be_recorded(self):
        stranger = Account.objects.create_user('listen_x', 'listen_x@test.local', 'Listenpw_2026!')
        other = _track(stranger, 'THEIRS')

        self.assertEqual(self._post(youtube_id='THEIRS').status_code, 404)
        other.refresh_from_db()
        self.assertEqual(other.play_count, 0)

    def test_saving_progress_never_counts_a_play(self):
        url = f'/api/audio/{self.track.youtube_id}/progress/'

        self.assertEqual(self.client.post(url, {'position': 5}, format='json').status_code, 200)
        self.assertEqual(self.client.post(url, {'position': 180, 'completed': True}, format='json').status_code, 200)

        self.assertEqual(self._play_count(), 0)
        self.assertTrue(AudioProgress.objects.get(audio=self.track).completed)

    def test_a_repeated_event_does_not_rerun_achievements(self):
        event_id = str(uuid.uuid4())
        self._post(event_id=event_id)

        with patch.object(AchievementService, 'check_after_listen') as check:
            retry = self._post(event_id=event_id)

        check.assert_not_called()
        self.assertNotIn('new_achievements', retry.data)


@override_settings(TIME_ZONE='Europe/Bucharest')
class EventDayTests(TransactionTestCase):
    def setUp(self):
        self.owner = Account.objects.create_user('event_day', 'day@test.local')
        self.track = _track(self.owner)
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.received = datetime(2026, 11, 3, 11, tzinfo=dt_timezone.utc)

    def deliver(self, occurred_at, seconds, event_id=None):
        body = _event(event_id=event_id or str(uuid.uuid4()), occurred_at=occurred_at, duration_listened=seconds)
        with patch('django.utils.timezone.now', return_value=self.received):
            return self.client.post(RECORD_URL, body, format='json')

    def days(self):
        return list(ListeningStreak.objects.filter(user=self.owner).order_by('date').values_list(
            'date', 'tracks_played', 'duration_listened',
        ))

    def badges(self):
        return set(Achievement.objects.filter(user=self.owner).values_list('achievement_type', flat=True))

    def test_late_night_play_and_changed_retry_use_the_saved_event(self):
        identity = str(uuid.uuid4())
        first = self.deliver('2026-11-01T23:00:00Z', 80, identity)  # 01:00 yesterday
        retry = self.deliver('2026-11-03T10:00:00Z', 9, identity)
        self.assertEqual((first.status_code, retry.status_code), (201, 200))
        self.assertEqual(first.data['id'], retry.data['id'])
        self.assertEqual(self.days(), [(date(2026, 11, 2), 1, 80)])
        self.assertEqual(self.badges(), {'night_owl'})
        self.assertEqual([a['achievement_type'] for a in first.data['new_achievements']], ['night_owl'])
        self.assertNotIn('new_achievements', retry.data)

    def test_daytime_play_delivered_at_night_does_not_earn_a_badge(self):
        self.received = datetime(2026, 11, 2, 23, tzinfo=dt_timezone.utc)
        self.assertEqual(self.deliver('2026-11-02T12:00:00Z', 35).status_code, 201)
        self.assertEqual(self.badges(), set())
        self.assertEqual(self.days(), [(date(2026, 11, 2), 1, 35)])

    def test_late_spring_day_fills_a_past_streak_across_local_midnight(self):
        # The middle local day lasts 23 hours. Its missing plays arrive last.
        self.deliver('2026-03-29T21:00:00Z', 20)  # March 30, 00:00
        self.deliver('2026-03-28T21:59:59Z', 10)
        self.assertNotIn('streak_3', self.badges())
        self.deliver('2026-03-29T01:30:00Z', 43)  # 04:30, both badge windows
        self.deliver('2026-03-28T22:00:00Z', 11)
        self.assertEqual(self.days(), [
            (date(2026, 3, 28), 1, 10), (date(2026, 3, 29), 2, 54), (date(2026, 3, 30), 1, 20),
        ])
        self.assertEqual(self.badges(), {'night_owl', 'early_bird', 'streak_3'})

    def test_both_occurrences_of_the_fall_hour_count_once(self):
        for offset, seconds in (('+02:00', 17), ('+03:00', 29)):
            identity = str(uuid.uuid4())
            moment = '2026-10-25T03:30:00' + offset
            self.assertEqual(self.deliver(moment, seconds, identity).status_code, 201)
            self.assertEqual(self.deliver(moment, seconds, identity).status_code, 200)
        self.assertEqual(self.days(), [(date(2026, 10, 25), 2, 46)])
        self.assertEqual(self.badges(), {'night_owl'})
        self.assertEqual(ListeningHistory.objects.values('listened_at').distinct().count(), 2)
        self.track.refresh_from_db()
        self.assertEqual(self.track.play_count, 2)

    def test_failed_daily_write_rolls_back_the_play(self):
        identity = str(uuid.uuid4())
        with patch.object(ListeningStreak, 'save', side_effect=RuntimeError('daily write failed')):
            with self.assertRaisesRegex(RuntimeError, 'daily write failed'):
                self.deliver('2026-11-02T12:00:00Z', 39, identity)
        self.track.refresh_from_db()
        self.assertEqual((self.track.play_count, self.track.last_played), (0, None))
        self.assertFalse(ListeningHistory.objects.exists())
        self.assertEqual(self.deliver('2026-11-02T12:00:00Z', 39, identity).status_code, 201)
        self.assertEqual(self.days(), [(date(2026, 11, 2), 1, 39)])

    def test_retry_finishes_failed_badges_without_recounting(self):
        identity = str(uuid.uuid4())
        # Fail after awarding Early Bird, before the badge transaction commits.
        with patch.object(AchievementService, '_check_streak_milestones', side_effect=RuntimeError('interrupted')):
            with self.assertRaisesRegex(RuntimeError, 'interrupted'):
                self.deliver('2026-11-02T03:00:00Z', 71, identity)  # 05:00
        self.assertEqual(self.days(), [(date(2026, 11, 2), 1, 71)])
        self.assertFalse(self.badges())
        retry = self.deliver('2026-11-03T10:00:00Z', 99, identity)
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(self.badges(), {'early_bird'})
        self.assertEqual([a['achievement_type'] for a in retry.data['new_achievements']], ['early_bird'])
        self.assertNotIn('new_achievements', self.deliver('2026-11-02T03:00:00Z', 71, identity).data)
        self.assertEqual(self.days(), [(date(2026, 11, 2), 1, 71)])
        self.track.refresh_from_db()
        self.assertEqual((ListeningHistory.objects.count(), self.track.play_count), (1, 1))

    def test_full_check_recovers_missing_clock_badges_without_recounting(self):
        ListeningHistory.objects.create(
            user=self.owner, audio=self.track, title='Legacy', channel_name='Chan',
            listened_at=datetime(2026, 3, 29, 1, 30, tzinfo=dt_timezone.utc),
        )
        earned = Achievement.objects.create(user=self.owner, achievement_type='night_owl', seen=True)
        url = '/api/stats/achievements/'
        self.assertEqual(self.client.post(url).data['total_new'], 1)
        self.assertEqual(self.client.post(url).data['total_new'], 0)
        self.assertEqual(self.badges(), {'early_bird', 'night_owl'})
        self.assertTrue(Achievement.objects.get(pk=earned.pk).seen)
        self.assertEqual(self.days(), [])

    def test_upgrade_rebuilds_days_from_history_and_preserves_awards(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        before = [('stats', '0004_widen_artist_snapshot')]
        executor.migrate(before)
        history = executor.loader.project_state(before).apps.get_model('stats', 'ListeningHistory')
        for seconds in (20, 36):
            history.objects.create(
                user_id=self.owner.pk, audio_id=self.track.pk, title='Legacy', channel_name='Chan',
                listened_at=datetime(2026, 3, 29, 21, tzinfo=dt_timezone.utc), duration_listened=seconds,
            )
        ListeningStreak.objects.create(user=self.owner, date=date(2026, 4, 1), tracks_played=2)
        award = Achievement.objects.create(user=self.owner, achievement_type='early_bird', seen=True)
        MigrationExecutor(connection).migrate(latest)
        self.assertEqual(self.days(), [(date(2026, 3, 30), 2, 56)])
        self.assertEqual(ListeningHistory.objects.count(), 2)
        self.assertEqual(Achievement.objects.get().pk, award.pk)
        award.refresh_from_db()
        self.assertTrue(award.seen)


class ArtistSnapshotTests(TransactionTestCase):
    """Exercise real commits. SQLite alone cannot catch a narrow varchar column."""

    def check_pair(self, artist, *, from_title=False):
        owner = Account.objects.create_user(f'artist{len(artist)}', f'artist{len(artist)}@test.local')
        client = APIClient()
        client.force_authenticate(owner)
        track = _track(owner, f'ARTIST_{len(artist)}')
        ordinary = _track(owner, f'NORMAL_{len(artist)}')
        if from_title:
            track.title = f'{artist} - X'
            track.save(update_fields=['title'])
        else:
            with patch('audio.tag_writer.write_metadata_to_file'):
                edit = client.post(f'/api/audio/{track.youtube_id}/metadata/apply/', {'artist': artist}, format='json')
            self.assertEqual(edit.status_code, 200)
            self.assertEqual(edit.data['audio']['artist'], artist)

        events = [_event(youtube_id=item.youtube_id, event_id=str(uuid.uuid4())) for item in (track, ordinary)]
        entry_ids = []
        for event, expected in zip(events, (artist, ordinary.channel_name)):
            response = client.post(RECORD_URL, event, format='json')
            self.assertEqual(response.status_code, 201)
            self.assertEqual(response.data['artist'], expected)
            entry_ids.append(response.data['id'])

        # A retry must return the original snapshot even if the library changed.
        Audio.objects.filter(pk=track.pk).update(artist='Edited later')
        for event, expected, entry_id in zip(events, (artist, ordinary.channel_name), entry_ids):
            retry = client.post(RECORD_URL, event, format='json')
            self.assertEqual(retry.status_code, 200)
            entry = ListeningHistory.objects.get(pk=entry_id, user=owner, event_id=event['event_id'])
            self.assertEqual((retry.data['id'], retry.data['artist']), (entry.pk, expected))
            self.assertEqual(entry.artist, expected)
        self.assertEqual(ListeningHistory.objects.filter(user=owner).count(), 2)
        self.assertEqual(list(Audio.objects.filter(owner=owner).values_list('play_count', flat=True)), [1, 1])

    def test_library_artist_and_following_play_survive_retries(self):
        for length in (255, 256, 500):
            with self.subTest(length=length):
                self.check_pair('Ș' * (length - 1) + '🎵')
        # PostgreSQL silently discards excess spaces when writing a narrow varchar.
        self.check_pair('Ș' * 255 + '  ')

    def test_long_artist_derived_from_title(self):
        self.check_pair('É' * 496, from_title=True)

    def test_invalid_artist_rejected_before_edit_or_tagging(self):
        owner = Account.objects.create_user('artist_edit', 'artist_edit@test.local')
        track = _track(owner)
        client = APIClient()
        client.force_authenticate(owner)
        url = f'/api/audio/{track.youtube_id}/metadata/'
        too_long = 'é' * 501
        with patch('audio.tag_writer.write_metadata_to_file') as tags:
            for value in (too_long, 'invalid\x00name', None, ['not text'], 42):
                with self.subTest(value=value):
                    response = client.post(url + 'apply/', {'artist': value, 'album': 'Changed'}, format='json')
                    self.assertEqual(response.status_code, 400)
                    self.assertIn('artist', response.data)
            malformed = client.post(url + 'apply/', br'{"artist":"\ud800"}', content_type='application/json')
            self.assertEqual(malformed.status_code, 400)
            self.assertIn('artist', malformed.data)
            result = MetadataResult(artist=too_long, confidence=1)
            with patch.object(metadata_fetcher, 'search_musicbrainz', return_value=[result]):
                self.assertEqual(client.post(url + 'auto/', {}, format='json').status_code, 400)
            tags.assert_not_called()
        track.refresh_from_db()
        self.assertEqual((track.artist, track.album, track.metadata_updated), ('', '', None))


@unittest.skipUnless(connection.vendor == 'postgresql', 'needs real concurrent transactions')
@override_settings(TIME_ZONE='UTC')
class ConcurrentDeliveryTests(TransactionTestCase):
    def deliver_together(self, owner, events):
        start = threading.Barrier(len(events))

        def deliver(event):
            client = APIClient()
            client.force_authenticate(owner)
            try:
                start.wait(timeout=10)
                return client.post(RECORD_URL, event, format='json')
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=len(events)) as workers:
            return list(workers.map(deliver, events, timeout=30))

    def test_simultaneous_retries_count_once(self):
        owner = Account.objects.create_user('race_u', 'race_u@test.local', 'Racepw_2026!')
        track = _track(owner)
        event_id = str(uuid.uuid4())
        responses = self.deliver_together(owner, [_event(event_id=event_id)] * 4)

        track.refresh_from_db()
        self.assertEqual(sorted(r.status_code for r in responses), [200, 200, 200, 201])
        self.assertEqual(ListeningHistory.objects.filter(event_id=event_id).count(), 1)
        self.assertEqual(track.play_count, 1)
        day = ListeningStreak.objects.get(user=owner)
        self.assertEqual((day.tracks_played, day.duration_listened), (1, 20))

    def test_concurrent_tracks_add_every_duration_and_unlock_each_badge_once(self):
        owner = Account.objects.create_user('day_race', 'race@test.local')
        events = [
            _event(youtube_id=_track(owner, f'concurrent_{i}').youtube_id, event_id=str(uuid.uuid4()),
                   occurred_at='2025-06-10T04:30:00Z', duration_listened=i)
            for i in range(1, 7)
        ]
        responses = self.deliver_together(owner, events)
        self.assertEqual([r.status_code for r in responses], [201] * 6)
        day = ListeningStreak.objects.get(user=owner)
        self.assertEqual((day.date, day.tracks_played, day.duration_listened), (date(2025, 6, 10), 6, 21))
        unlocked = [a['achievement_type'] for r in responses for a in r.data.get('new_achievements', [])]
        self.assertCountEqual(unlocked, ['night_owl', 'early_bird'])
