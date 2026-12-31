"""View-level tests for the radio next-track algorithm (CODE_REVIEW_REPORT Step 25).

The radio views are the most intricate backend logic in the app and had no coverage above
the pure-math helpers in test_radio_features.py -- which is how the "Random from library"
fallback masqueraded as Sonic mode for every pre-F16 track (Step 6).

What is locked in here:
  * a seed belonging to another user is not addressable (BOLA);
  * Sonic mode ranks by acoustic distance and says so;
  * Auto-DJ honours durable skip feedback, at session start as well as mid-session.

The degradation path for a seed with no feature_vector lives in test_radio_sonic_fallback.py.

Run: python manage.py test audio --settings=config.settings_test
"""
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from unittest import mock, skipUnless

from django.db import connection, connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.forms.models import model_to_dict
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from audio.models import Audio
from audio.models_radio import RadioSession, RadioTrackFeedback
from audio.urls_radio import urlpatterns as radio_routes
from audio.views_radio import RadioNextTrackView
from audio.radio_features import HIGH_SKIP_THRESHOLD, high_skip_youtube_ids
from user.models import Account

SONIC_REASON = 'Sonically similar'
RANDOM_FALLBACK_REASON = 'Random from library'

SEED_VECTOR = [0.50, 0.40, 0.30, 0.20, 0.60, 0.50, 0.50]
NEAR_VECTOR = [0.51, 0.41, 0.31, 0.21, 0.61, 0.51, 0.51]
FAR_VECTOR = [0.99, 0.99, 0.99, 0.99, 0.99, 0.99, 0.99]

SEED_ENERGY = 0.50
# variety_level 0 keeps the candidate window at its narrowest, so the assertions below are
# about the ranking itself rather than about how the weighted pick happened to land.
NO_VARIETY = 0


def make_audio(owner, youtube_id, title='Track', channel_id='UC_radio',
               feature_vector=None, energy=None):
    return Audio.objects.create(
        owner=owner,
        youtube_id=youtube_id,
        title=title,
        channel_id=channel_id,
        channel_name='Radio Test Channel',
        duration=180,
        file_path=f'Radio Test Channel/{youtube_id}.m4a',
        file_size=1024,
        published_date=timezone.now(),
        feature_vector=feature_vector or [],
        energy=energy,
    )


class RadioSeedOwnershipTests(TestCase):
    """A radio seed is addressed by youtube_id, so it needs the same owner scoping as the
    library itself -- otherwise it becomes an oracle for another account's track titles."""

    @classmethod
    def setUpTestData(cls):
        cls.user = Account.objects.create_user('radio_owner', 'ro@test.local', 'Radiopw_2026!')
        cls.other = Account.objects.create_user('radio_other', 'rx@test.local', 'Radiopw_2026!')
        cls.other_track = make_audio(cls.other, 'OTHER_SEED', 'Someone Elses Song')
        make_audio(cls.user, 'OWN_TRACK', 'My Song')

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def test_long_artist_only_bounds_session_display(self):
        audio = Audio.objects.get(owner=self.user)
        for length in (200, 201, 500):
            artist = 'Ș' * length
            Audio.objects.filter(pk=audio.pk).update(artist=artist)
            audio.refresh_from_db()
            before = model_to_dict(audio)
            for mode in ('track', 'sonic', 'artist'):
                with self.subTest(mode=mode, length=length), transaction.atomic():
                    response = self.client.post('/api/radio/start/', {
                        'mode': mode, 'seed_youtube_id': audio.youtube_id, 'seed_channel_id': audio.channel_id,
                    }, format='json')
                    self.assertEqual(response.status_code, 200)
                    result = response.json()
                    session = result['session']
                    title = f'Radio based on {artist}' if mode == 'artist' else audio.title
                    self.assertEqual(session['seed_artist'], artist[:200])
                    self.assertEqual(session['seed_title'], title[:500])
                    self.assertEqual(session['seed_channel_id'], audio.channel_id)
                    self.assertEqual(session['seed_youtube_id'], audio.youtube_id)
                    self.assertEqual(session['current_youtube_id'], audio.youtube_id)
                    self.assertEqual(result['first_track']['youtube_id'], audio.youtube_id)
                    self.assertEqual(RadioSession.objects.get(user=self.user).played_youtube_ids, [audio.youtube_id])
                    audio.refresh_from_db()
                    self.assertEqual(model_to_dict(audio), before)

    def test_track_mode_rejects_another_users_seed(self):
        response = self.client.post(
            '/api/radio/start/',
            {'mode': 'track', 'seed_youtube_id': 'OTHER_SEED'},
            format='json',
        )
        self.assertEqual(response.status_code, 404)

    def test_sonic_mode_rejects_another_users_seed(self):
        response = self.client.post(
            '/api/radio/start/',
            {'mode': 'sonic', 'seed_youtube_id': 'OTHER_SEED'},
            format='json',
        )
        self.assertEqual(response.status_code, 404)

    def test_rejection_leaks_nothing_about_the_other_users_track(self):
        response = self.client.post(
            '/api/radio/start/',
            {'mode': 'sonic', 'seed_youtube_id': 'OTHER_SEED'},
            format='json',
        )
        self.assertNotIn(self.other_track.title, response.content.decode())

    def test_unknown_seed_is_indistinguishable_from_another_users_seed(self):
        missing = self.client.post(
            '/api/radio/start/',
            {'mode': 'sonic', 'seed_youtube_id': 'NO_SUCH_ID'},
            format='json',
        )
        foreign = self.client.post(
            '/api/radio/start/',
            {'mode': 'sonic', 'seed_youtube_id': 'OTHER_SEED'},
            format='json',
        )
        self.assertEqual(missing.status_code, foreign.status_code)
        self.assertEqual(missing.json(), foreign.json())


class SonicNextTrackTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = Account.objects.create_user('sonic_v', 'sv@test.local', 'Radiopw_2026!')
        cls.seed = make_audio(
            cls.user, 'SEED', 'Seed', feature_vector=SEED_VECTOR, energy=SEED_ENERGY,
        )
        cls.near_ids = set()
        for index in range(3):
            near = make_audio(
                cls.user, f'NEAR_{index}', f'Near {index}',
                channel_id='UC_near', feature_vector=NEAR_VECTOR, energy=SEED_ENERGY,
            )
            cls.near_ids.add(near.youtube_id)
        cls.far = make_audio(
            cls.user, 'FAR', 'Far', channel_id='UC_far',
            feature_vector=FAR_VECTOR, energy=SEED_ENERGY,
        )

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        start = self.client.post(
            '/api/radio/start/',
            {'mode': 'sonic', 'seed_youtube_id': 'SEED', 'variety_level': NO_VARIETY},
            format='json',
        )
        self.assertEqual(start.status_code, 200)
        self.assertTrue(start.json()['features_ready'])

    def test_next_track_is_an_acoustic_neighbour(self):
        response = self.client.get('/api/radio/next/')

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertIn(body['track']['youtube_id'], self.near_ids)
        self.assertEqual(body['reason'], SONIC_REASON)

    def test_the_acoustically_distant_track_is_not_reached_first(self):
        response = self.client.get('/api/radio/next/')

        self.assertNotEqual(response.json()['track']['youtube_id'], self.far.youtube_id)

    def test_a_sonic_session_never_reports_the_random_fallback(self):
        response = self.client.get('/api/radio/next/')

        self.assertNotEqual(response.json()['reason'], RANDOM_FALLBACK_REASON)


class AutoDjSkipFeedbackTests(TestCase):
    """Auto-DJ reads durable RadioTrackFeedback, not just the in-session skip list, so a track
    the user keeps skipping stays out of future sessions too."""

    # 'focus' targets ~0.45 at the start of a session and drifts to ~0.51; parking the
    # repeatedly-skipped track dead on that target means only the skip filter can keep it out.
    SKIPPED_ENERGY = 0.48
    NEIGHBOUR_ENERGIES = (0.47, 0.49, 0.50, 0.51, 0.52)

    @classmethod
    def setUpTestData(cls):
        cls.user = Account.objects.create_user('autodj_u', 'ad@test.local', 'Radiopw_2026!')
        cls.skipped = make_audio(cls.user, 'SKIPPED', 'Skipped Often', energy=cls.SKIPPED_ENERGY)
        for index, energy in enumerate(cls.NEIGHBOUR_ENERGIES):
            make_audio(cls.user, f'KEEP_{index}', f'Keeper {index}', energy=energy)

        for _ in range(HIGH_SKIP_THRESHOLD):
            RadioTrackFeedback.objects.create(
                user=cls.user,
                youtube_id='SKIPPED',
                channel_id='UC_radio',
                feedback_type='skipped',
                radio_mode='autodj',
            )

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def start_autodj(self):
        response = self.client.post(
            '/api/radio/start/',
            {'mode': 'autodj', 'curve': 'focus', 'variety_level': NO_VARIETY},
            format='json',
        )
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_session_does_not_open_on_a_repeatedly_skipped_track(self):
        first_track = self.start_autodj()['first_track']

        self.assertIsNotNone(first_track)
        self.assertNotEqual(first_track['youtube_id'], 'SKIPPED')

    def test_next_track_excludes_a_repeatedly_skipped_track(self):
        self.start_autodj()

        # Fewer requests than there are keepers, so the pool never empties into the random
        # fallback -- which is deliberately unfiltered and would serve anything left.
        for _ in range(len(self.NEIGHBOUR_ENERGIES) - 2):
            response = self.client.get('/api/radio/next/')
            self.assertEqual(response.status_code, 200)
            self.assertNotEqual(response.json()['track']['youtube_id'], 'SKIPPED')

    def test_a_track_below_the_threshold_stays_eligible(self):
        RadioTrackFeedback.objects.filter(youtube_id='SKIPPED').first().delete()

        seen = set()
        self.start_autodj()
        for _ in range(len(self.NEIGHBOUR_ENERGIES)):
            response = self.client.get('/api/radio/next/')
            if response.status_code != 200:
                break
            seen.add(response.json()['track']['youtube_id'])

        self.assertIn('SKIPPED', seen)

    def test_another_users_skip_history_does_not_filter_this_users_radio(self):
        stranger = Account.objects.create_user('autodj_x', 'ax@test.local', 'Radiopw_2026!')
        for index, energy in enumerate(self.NEIGHBOUR_ENERGIES):
            make_audio(stranger, f'STRANGER_{index}', f'Stranger {index}', energy=energy)
        make_audio(stranger, 'SKIPPED', 'Skipped Often', energy=self.SKIPPED_ENERGY)

        stranger_client = APIClient()
        stranger_client.force_authenticate(user=stranger)
        stranger_client.post(
            '/api/radio/start/',
            {'mode': 'autodj', 'curve': 'focus', 'variety_level': NO_VARIETY},
            format='json',
        )

        seen = set()
        for _ in range(len(self.NEIGHBOUR_ENERGIES)):
            response = stranger_client.get('/api/radio/next/')
            if response.status_code != 200:
                break
            seen.add(response.json()['track']['youtube_id'])

        self.assertIn('SKIPPED', seen)


class RadioProgressTests(TestCase):
    """SW-025: recency is bounded, but every successful pick counts."""

    def setUp(self):
        self.owner = Account.objects.create_user('radio_progress', 'progress@test.local')
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def post(self, action, **data):
        response = self.client.post(f'/api/radio/{action}/', data, format='json')
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_winddown_reaches_its_terminal_target_at_every_history_limit(self):
        # Enough tracks to leave a candidate outside the last 20 plus one skip.
        # With only 22 tracks, the 28 picks must also include replays.
        for i in range(22):
            make_audio(self.owner, f'song{i}', energy=0.9 - i * 0.04)

        for limit in (10, 25, 50):
            with self.subTest(limit=limit):
                start = self.post('start', mode='autodj', curve='winddown')
                self.assertEqual(start['session']['tracks_played'], 1)
                self.post('settings', max_history_size=limit)
                self.post('skip', youtube_id=start['first_track']['youtube_id'])
                targets = []
                totals = []
                for _ in range(27):
                    response = self.client.get('/api/radio/next/')
                    self.assertEqual(response.status_code, 200, response.content)
                    pick = response.json()
                    targets.append(float(pick['reason'].split('energy ~')[1]))
                    totals.append((pick['queue_position'], pick['total_played']))
                # The opening pick has target 0.90. Each interval drops 0.032
                # until the 26th pick, then the curve stays at 0.10.
                expected = [max(100, 900 - 32 * i) / 1000 for i in range(1, 28)]
                self.assertEqual(targets, [round(value, 2) for value in expected])
                self.assertEqual(totals, [(n, n) for n in range(2, 29)])
                status = self.client.get('/api/radio/status/').json()['session']
                self.assertEqual((status['tracks_played'], status['tracks_skipped']), (28, 1))
                stopped = self.post('stop')
                self.assertEqual((stopped['tracks_played'], stopped['tracks_skipped']), (28, 1))

    def test_replayed_and_reskipped_ids_move_back_inside_the_exclusion_window(self):
        session = RadioSession.objects.create(user=self.owner)
        for skipped, size in ((False, 20), (True, 10)):
            with self.subTest(skipped=skipped):
                ids = [f'{skipped}-{i}' for i in range(size + 2)]
                for track in [*ids[:-1], ids[0], ids[-1]]:
                    session.add_to_history(track, was_skipped=skipped)
                self.assertIn(ids[0], session.get_excluded_ids())
                self.assertNotIn(ids[1], session.get_excluded_ids())
                recent = session.skipped_youtube_ids if skipped else session.played_youtube_ids
                self.assertEqual(recent, [*ids[1:-1], ids[0], ids[-1]])

    def test_settings_require_valid_object_and_explicit_reset(self):
        session = RadioSession.objects.create(user=self.owner)
        for path in ('/api/radio/settings/', '/api/v1/radio/settings/'):
            session.liked_channels = ['a']
            session.disliked_channels = ['b']
            session.played_youtube_ids = list(map(str, range(12)))
            session.skipped_youtube_ids = ['c']
            session.save()
            before = RadioSession.objects.values().get(pk=session.pk)
            for payload in (
                ['bad'], {'reset_learning': 'false'}, {'reset_learning': 'yes'},
                {'reset_learning': None}, {'reset_learning': 1}, {'variety_level': 'bad'},
                {'variety_level': None}, {'variety_level': False}, {'variety_level': -1},
                {'max_history_size': 9}, {'max_history_size': 201}, {'max_history_size': None},
                {'reset_learning': True, 'max_history_size': 10, 'variety_level': 101},
            ):
                with self.subTest(path=path, payload=payload):
                    self.assertEqual(self.client.post(path, payload, format='json').status_code, 400)
                    self.assertEqual(RadioSession.objects.values().get(pk=session.pk), before)
            for reset, level, size in ((False, 0, 200), (True, 100, 10)):
                result = self.client.post(path, {
                    'reset_learning': reset, 'variety_level': str(level), 'max_history_size': str(size),
                }, format='json')
                self.assertEqual(result.status_code, 200)
                session.refresh_from_db()
                self.assertEqual((session.variety_level, session.max_history_size), (level, size))
                self.assertEqual(result.json()["variety_level"], level)
                self.assertEqual(self.client.get(path).json()["variety_level"], level)
                self.assertEqual(session.liked_channels, [] if reset else ['a'])
                self.assertEqual(session.disliked_channels, [] if reset else ['b'])
                self.assertEqual(session.played_youtube_ids, list(map(str, range(12)))[-size:])
                self.assertEqual(session.skipped_youtube_ids, ['c'])

    def test_shrinking_history_and_resetting_learning_preserve_totals(self):
        session = RadioSession.objects.create(user=self.owner)
        for i in range(35):
            session.add_to_history(str(i))
            session.add_to_history(str(i), was_skipped=True)
        self.post('settings', max_history_size=10, reset_learning=True)
        session.refresh_from_db()
        self.assertEqual(session.played_youtube_ids, list(map(str, range(25, 35))))
        self.assertEqual(session.skipped_youtube_ids, list(map(str, range(5, 35))))
        status = self.client.get('/api/radio/status/').json()['session']
        self.assertEqual((status['tracks_played'], status['tracks_skipped']), (35, 35))
        session.reset()
        reset = self.client.get('/api/radio/status/').json()['session']
        self.assertEqual((reset['tracks_played'], reset['tracks_skipped']), (0, 0))

    def test_feedback_and_exhaustion_never_advance_the_session(self):
        make_audio(self.owner, 'seed')
        self.post('start', mode='track', seed_youtube_id='seed')
        self.post('like', youtube_id='seed', feedback_type='played')
        self.post('skip', youtube_id='seed')
        self.post('skip', youtube_id='seed')
        self.assertEqual(self.client.get('/api/radio/next/').status_code, 404)
        status = self.client.get('/api/radio/status/').json()['session']
        self.assertEqual((status['tracks_played'], status['tracks_skipped']), (1, 2))
        empty = self.post('start', mode='artist', seed_channel_id='absent', seed_youtube_id='seed')
        self.assertIsNone(empty['first_track'])
        self.assertEqual(empty['session']['tracks_played'], 0)
        self.assertEqual(empty['session']['tracks_skipped'], 0)

    def test_exhausted_autodj_pool_still_counts_the_random_fallback(self):
        make_audio(self.owner, 'only', energy=0.2)
        for _ in range(HIGH_SKIP_THRESHOLD):
            RadioTrackFeedback.objects.create(user=self.owner, youtube_id='only', feedback_type='skipped')
        empty = self.post('start', mode='autodj', curve='winddown')
        self.assertIsNone(empty['first_track'])
        pick = self.client.get('/api/radio/next/').json()
        self.assertEqual(pick['reason'], RANDOM_FALLBACK_REASON)
        self.assertEqual((pick['track']['youtube_id'], pick['total_played']), ('only', 1))
        self.assertEqual(self.client.get('/api/radio/next/').status_code, 404)
        self.assertEqual(self.post('stop')['tracks_played'], 1)


class RadioProgressUpgradeTests(TransactionTestCase):
    def test_existing_sessions_keep_their_retained_totals_and_can_continue(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        before = [('audio', '0019_progress_order')]
        previous = executor.migrate(before).apps.get_model('audio', 'RadioSession')
        owner = Account.objects.create_user('old_radio', 'old_radio@test.local')
        old = previous.objects.create(
            user_id=owner.pk, current_youtube_id='b', played_youtube_ids=['a', 'b'], skipped_youtube_ids=['a'],
        )
        MigrationExecutor(connection).migrate(latest)
        session = RadioSession.objects.get(user=owner)
        self.assertEqual((session.updated_at, session.current_youtube_id), (old.updated_at, 'b'))
        session.add_to_history('a')
        client = APIClient()
        client.force_authenticate(owner)
        status = client.get('/api/radio/status/').json()['session']
        self.assertEqual((status['tracks_played'], status['tracks_skipped']), (3, 1))


class RadioHistoryTests(TestCase):
    """AUD-04: a request holding an older copy of the session never erases newer history."""

    def test_an_older_copy_adds_to_the_history_instead_of_replacing_it(self):
        user = Account.objects.create_user('history_u', 'history@test.local', 'Radiopw_2026!')
        session = RadioSession.objects.create(user=user, mode='track')
        older_copy = RadioSession.objects.get(pk=session.pk)

        session.add_to_history('PLAYED_FIRST')
        older_copy.add_to_history('SKIPPED_LATER', was_skipped=True)

        stored = RadioSession.objects.get(pk=session.pk)
        self.assertEqual(stored.played_youtube_ids, ['PLAYED_FIRST'])
        self.assertEqual(stored.skipped_youtube_ids, ['SKIPPED_LATER'])
        self.assertEqual(stored.current_youtube_id, 'SKIPPED_LATER')
        self.assertEqual(older_copy.played_youtube_ids, ['PLAYED_FIRST'])


class RadioFeedbackValidationTests(TestCase):
    """AUD-09: each feedback endpoint stores only what it learns from, and only well-formed reports."""

    LIKE_URL = '/api/radio/like/'
    SKIP_URL = '/api/radio/skip/'
    TRACK = 'FEEDBACK_TRACK'
    CHANNEL = 'UC_radio'
    EARLIER_TRACK = 'EARLIER_TRACK'
    EARLIER_CHANNEL = 'UC_earlier'
    TRACK_SECONDS = 200
    TOO_LARGE_TO_STORE = 2 ** 31
    NOT_DURATIONS = (-1, 'abc', None, TOO_LARGE_TO_STORE)

    def setUp(self):
        self.user = Account.objects.create_user('feedback_u', 'feedback_u@test.local', 'Radiopw_2026!')
        make_audio(self.user, self.TRACK, channel_id=self.CHANNEL)
        make_audio(self.user, self.EARLIER_TRACK, channel_id=self.EARLIER_CHANNEL)
        RadioSession.objects.create(
            user=self.user, mode='track', seed_youtube_id=self.TRACK, current_youtube_id=self.TRACK,
            played_youtube_ids=[self.EARLIER_TRACK, self.TRACK],
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.client.raise_request_exception = False

    def report(self, url, **fields):
        return self.client.post(url, {'youtube_id': self.TRACK, **fields}, format='json')

    def session(self):
        return RadioSession.objects.get(user=self.user)

    def stored_feedback_types(self):
        return list(RadioTrackFeedback.objects.filter(user=self.user).values_list('feedback_type', flat=True))

    def assert_nothing_recorded_or_learned(self):
        self.assertEqual(self.stored_feedback_types(), [])
        self.assertEqual(self.session().liked_channels, [])
        self.assertEqual(self.session().disliked_channels, [])

    def test_the_like_endpoint_refuses_a_skip(self):
        for _ in range(HIGH_SKIP_THRESHOLD):
            response = self.report(
                self.LIKE_URL, feedback_type='skipped', listen_duration=0, track_duration=self.TRACK_SECONDS,
            )
            self.assertEqual(response.status_code, 400, response.content)

        self.assert_nothing_recorded_or_learned()
        self.assertEqual(high_skip_youtube_ids(self.user), set())

    def test_the_like_endpoint_refuses_an_unknown_feedback_type(self):
        response = self.report(self.LIKE_URL, feedback_type='loved')

        self.assertEqual(response.status_code, 400, response.content)
        self.assert_nothing_recorded_or_learned()

    def test_each_positive_feedback_type_is_stored_and_learned_from(self):
        for feedback_type in ('played', 'liked', 'repeated'):
            with self.subTest(feedback_type):
                response = self.report(self.LIKE_URL, feedback_type=feedback_type)
                self.assertEqual(response.status_code, 200, response.content)

        self.assertEqual(sorted(self.stored_feedback_types()), ['liked', 'played', 'repeated'])
        self.assertEqual(self.session().liked_channels, [self.CHANNEL])

    def test_positive_feedback_without_a_type_counts_as_played(self):
        response = self.report(self.LIKE_URL, listen_duration=self.TRACK_SECONDS, track_duration=self.TRACK_SECONDS)

        self.assertEqual(response.json(), {'message': 'Feedback recorded', 'learning_applied': True})
        self.assertEqual(self.stored_feedback_types(), ['played'])

    def test_durations_that_are_not_whole_non_negative_seconds_are_refused(self):
        for url in (self.LIKE_URL, self.SKIP_URL):
            for field in ('listen_duration', 'track_duration'):
                for not_a_duration in self.NOT_DURATIONS:
                    with self.subTest(url=url, field=field, value=not_a_duration):
                        durations = {'listen_duration': 1, 'track_duration': self.TRACK_SECONDS, field: not_a_duration}

                        response = self.report(url, **durations)

                        self.assertEqual(response.status_code, 400, response.content)
                        self.assert_nothing_recorded_or_learned()

    def test_a_report_without_a_track_is_refused(self):
        for url in (self.LIKE_URL, self.SKIP_URL):
            with self.subTest(url=url):
                response = self.client.post(url, {'listen_duration': 1}, format='json')

                self.assertEqual(response.status_code, 400, response.content)
                self.assert_nothing_recorded_or_learned()

    def test_feedback_for_a_track_that_is_not_the_current_one_is_dropped(self):
        for url in (self.LIKE_URL, self.SKIP_URL):
            with self.subTest(url=url):
                response = self.client.post(
                    url, {'youtube_id': self.EARLIER_TRACK, 'listen_duration': 1, 'track_duration': self.TRACK_SECONDS},
                    format='json',
                )

                self.assertEqual(response.status_code, 409, response.content)
                self.assert_nothing_recorded_or_learned()
                self.assertEqual(self.session().current_youtube_id, self.TRACK)
                self.assertEqual(self.session().skipped_youtube_ids, [])

    def test_feedback_is_dropped_when_the_session_has_no_current_track(self):
        RadioSession.objects.filter(user=self.user).update(current_youtube_id='')

        for url in (self.LIKE_URL, self.SKIP_URL):
            with self.subTest(url=url):
                self.assertEqual(self.report(url).status_code, 409)
                self.assert_nothing_recorded_or_learned()

    def test_feedback_follows_the_session_from_one_track_to_the_next(self):
        RadioSession.objects.filter(user=self.user).delete()
        started = self.client.post('/api/radio/start/', {'mode': 'track', 'seed_youtube_id': self.TRACK}, format='json')
        first = started.json()['first_track']['youtube_id']
        self.assertEqual(self.client.post(self.LIKE_URL, {'youtube_id': first}, format='json').status_code, 200)

        second = self.client.get('/api/radio/next/').json()['track']['youtube_id']

        self.assertNotEqual(second, first)
        self.assertEqual(self.client.post(self.LIKE_URL, {'youtube_id': first}, format='json').status_code, 409)
        self.assertEqual(self.client.post(self.SKIP_URL, {'youtube_id': second}, format='json').status_code, 200)
        self.assertEqual(self.stored_feedback_types(), ['skipped', 'played'])

    def test_an_early_skip_is_still_stored_and_learned_from(self):
        response = self.report(self.SKIP_URL, listen_duration=1, track_duration=self.TRACK_SECONDS)

        self.assertEqual(response.json(), {'message': 'Skip recorded', 'learning_applied': True})
        self.assertEqual(self.stored_feedback_types(), ['skipped'])
        self.assertEqual(self.session().disliked_channels, [self.CHANNEL])


class RadioFeedbackSemanticsScenarioTests(TestCase):
    """Audit regression test 9: what the like route refuses, and which route may store a skip."""

    LIKE_ROUTE = 'radio-like'
    SKIP_ROUTE = 'radio-skip'
    TRACK = 'SEMANTIC_X'
    CHANNEL = 'UC_semantic_x'
    OTHER_TRACKS = ('SEMANTIC_Y', 'SEMANTIC_Z')
    OTHER_CHANNEL = 'UC_semantic_other'
    TRACK_SECONDS = 200
    A_SKIP_REPORT = {
        'youtube_id': TRACK, 'feedback_type': 'skipped', 'listen_duration': 0, 'track_duration': TRACK_SECONDS,
    }
    NOT_POSITIVE_TYPES = (
        'skipped', 'SKIPPED', ' skipped', 'Liked', 'loved', 'liked,skipped', '', None, 0, True, ['liked'],
        {'liked': True},
    )

    def setUp(self):
        self.user = Account.objects.create_user('semantics_u', 'semantics_u@test.local', 'Radiopw_2026!')
        make_audio(self.user, self.TRACK, channel_id=self.CHANNEL)
        for youtube_id in self.OTHER_TRACKS:
            make_audio(self.user, youtube_id, channel_id=self.OTHER_CHANNEL)
        RadioTrackFeedback.objects.create(
            user=self.user, youtube_id=self.OTHER_TRACKS[0], channel_id=self.OTHER_CHANNEL, feedback_type='played',
        )
        self.open_session_on_the_track()
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.client.raise_request_exception = False

    def open_session_on_the_track(self):
        """An active session playing the track, which has learned something already and holds no skip."""
        RadioTrackFeedback.objects.filter(user=self.user, feedback_type='skipped').delete()
        RadioSession.objects.update_or_create(user=self.user, defaults={
            'mode': 'track', 'seed_youtube_id': self.TRACK, 'current_youtube_id': self.TRACK, 'is_active': True,
            'played_youtube_ids': [self.TRACK], 'skipped_youtube_ids': [],
            'liked_channels': [self.OTHER_CHANNEL], 'disliked_channels': [self.CHANNEL],
        })

    def everything_radio_has_stored(self):
        session = model_to_dict(RadioSession.objects.get(user=self.user))
        feedback = list(RadioTrackFeedback.objects.filter(user=self.user).order_by('pk').values())
        return session, feedback

    def skip_telemetry(self):
        skipped = RadioTrackFeedback.objects.filter(user=self.user, feedback_type='skipped')
        session = RadioSession.objects.get(user=self.user)
        return list(skipped.values_list('youtube_id', flat=True)), session.skipped_youtube_ids

    def test_the_like_route_refuses_what_is_not_positive_feedback_and_changes_nothing(self):
        liked = {'youtube_id': self.TRACK, 'feedback_type': 'liked'}
        refused_reports = [
            self.A_SKIP_REPORT,
            *({**liked, 'feedback_type': not_positive} for not_positive in self.NOT_POSITIVE_TYPES),
            {**liked, 'listen_duration': -1, 'track_duration': self.TRACK_SECONDS},
            {**liked, 'listen_duration': 1, 'track_duration': -self.TRACK_SECONDS},
        ]
        stored_before = self.everything_radio_has_stored()

        for report in refused_reports:
            with self.subTest(report=report):
                response = self.client.post(reverse(self.LIKE_ROUTE), report, format='json')

                self.assertEqual(response.status_code, 400, response.content)
                self.assertEqual(self.everything_radio_has_stored(), stored_before)

        accepted = self.client.post(reverse(self.LIKE_ROUTE), liked, format='json')
        self.assertEqual(accepted.status_code, 200, accepted.content)
        self.assertNotEqual(self.everything_radio_has_stored(), stored_before)

    def test_no_route_but_skip_stores_skip_telemetry(self):
        other_routes = [route.name for route in radio_routes if route.name != self.SKIP_ROUTE]
        self.assertIn(self.LIKE_ROUTE, other_routes)
        report = {**self.A_SKIP_REPORT, 'mode': 'track', 'seed_youtube_id': self.TRACK}

        for route in other_routes:
            with self.subTest(route=route):
                self.open_session_on_the_track()

                self.client.get(reverse(route), report)
                self.client.post(reverse(route), report, format='json')

                self.assertEqual(self.skip_telemetry(), ([], []))

        self.open_session_on_the_track()
        response = self.client.post(reverse(self.SKIP_ROUTE), self.A_SKIP_REPORT, format='json')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.skip_telemetry(), ([self.TRACK], [self.TRACK]))


@skipUnless(connection.vendor == 'postgresql', 'SQLite has no row locks to race on')
class ConcurrentNextTrackTests(TransactionTestCase):
    """AUD-04: two simultaneous `next` requests get two different tracks, and both are remembered."""

    # Long enough for both requests to have picked if nothing makes them take turns.
    OVERLAP_WAIT_SECONDS = 2

    def test_simultaneous_requests_get_different_tracks(self):
        user = Account.objects.create_user('race_radio', 'race_radio@test.local', 'Radiopw_2026!')
        make_audio(user, 'SEED')
        for youtube_id in ('TRACK_A', 'TRACK_B', 'TRACK_C'):
            make_audio(user, youtube_id)
        RadioSession.objects.create(user=user, mode='track', seed_youtube_id='SEED')
        both_picked = threading.Barrier(2)
        returned = []

        def first_eligible_then_wait_for_the_other(view, owner, session):
            # A deterministic pick, so only the overlap decides whether both choose the same track.
            track = (Audio.objects.filter(owner=owner).exclude(youtube_id__in=session.get_excluded_ids())
                     .order_by('youtube_id').first())
            try:
                both_picked.wait(timeout=self.OVERLAP_WAIT_SECONDS)
            except threading.BrokenBarrierError:
                pass
            return track, 'test pick'

        def ask_for_next():
            try:
                client = APIClient()
                client.force_authenticate(user=user)
                pick = client.get('/api/radio/next/').json()
                returned.append((pick['track']['youtube_id'], pick['total_played']))
            finally:
                connections.close_all()

        with mock.patch.object(RadioNextTrackView, '_get_next_track', first_eligible_then_wait_for_the_other):
            threads = [threading.Thread(target=ask_for_next) for _ in range(2)]
            [thread.start() for thread in threads]
            [thread.join() for thread in threads]

        self.assertEqual(sorted(returned), [('TRACK_A', 1), ('TRACK_B', 2)])
        self.assertEqual(sorted(RadioSession.objects.get(user=user).played_youtube_ids), ['TRACK_A', 'TRACK_B'])



class RadioLikeTransactionTests(TransactionTestCase):
    def setUp(self):
        self.owner = Account.objects.create_user('feedback_order', 'feedback_order@test.local')
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        make_audio(self.owner, 'first')
        make_audio(self.owner, 'second', channel_id='UC_other')
        self.session = RadioSession.objects.create(
            user=self.owner, mode='recent', current_youtube_id='first', played_youtube_ids=['first'],
            liked_channels=['prior'], disliked_channels=['UC_radio'],
        )

    def like(self, client):
        return client.post('/api/radio/like/', {'youtube_id': 'first', 'feedback_type': 'played'}, format='json')

    def test_insert_failure_rolls_back_learning(self):
        with mock.patch.object(RadioTrackFeedback.objects, 'create', side_effect=RuntimeError('insert failed')):
            with self.assertRaisesRegex(RuntimeError, 'insert failed'):
                self.like(self.client)
        self.session.refresh_from_db()
        self.assertEqual(self.session.liked_channels, ['prior'])
        self.assertEqual(self.session.disliked_channels, ['UC_radio'])
        self.assertFalse(RadioTrackFeedback.objects.exists())

    def like_during(self, action):
        pids = Queue()

        def submit():
            try:
                client = APIClient()
                client.force_authenticate(self.owner)
                with connection.cursor() as cursor:
                    cursor.execute('SELECT pg_backend_pid()')
                    pids.put(cursor.fetchone()[0])
                return self.like(client)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(1) as pool:
            with transaction.atomic(), connection.cursor() as cursor:
                self.assertEqual(action().status_code, 200)
                pending = pool.submit(submit)
                worker = pids.get(timeout=5)
                deadline = time.monotonic() + 5
                while True:
                    cursor.execute('SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))', [worker])
                    if cursor.fetchone()[0]:
                        break
                    if pending.done() or time.monotonic() >= deadline:
                        self.fail('Feedback did not overlap the uncommitted radio update')
                    time.sleep(0.01)
            return pending.result(timeout=5)

    @skipUnless(connection.vendor == 'postgresql', 'Requires row locks')
    def test_like_after_next_rechecks_current_track(self):
        response = self.like_during(lambda: self.client.get('/api/radio/next/'))
        self.assertEqual(response.status_code, 409)
        self.session.refresh_from_db()
        self.assertEqual(self.session.current_youtube_id, 'second')
        self.assertEqual(self.session.liked_channels, ['prior'])
        self.assertFalse(RadioTrackFeedback.objects.exists())

    @skipUnless(connection.vendor == 'postgresql', 'Requires row locks')
    def test_like_after_reset_cannot_restore_prior_learning(self):
        response = self.like_during(lambda: self.client.post(
            '/api/radio/settings/', {'reset_learning': True}, format='json',
        ))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'message': 'Feedback recorded', 'learning_applied': True})
        self.session.refresh_from_db()
        self.assertEqual(self.session.liked_channels, ['UC_radio'])
        self.assertEqual(self.session.disliked_channels, [])
        self.assertEqual(RadioTrackFeedback.objects.get().youtube_id, 'first')
