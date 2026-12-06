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
from unittest import mock, skipUnless

from django.db import connection, connections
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
                returned.append(client.get('/api/radio/next/').json()['track']['youtube_id'])
            finally:
                connections.close_all()

        with mock.patch.object(RadioNextTrackView, '_get_next_track', first_eligible_then_wait_for_the_other):
            threads = [threading.Thread(target=ask_for_next) for _ in range(2)]
            [thread.start() for thread in threads]
            [thread.join() for thread in threads]

        self.assertEqual(sorted(returned), ['TRACK_A', 'TRACK_B'])
        self.assertEqual(sorted(RadioSession.objects.get(user=user).played_youtube_ids), ['TRACK_A', 'TRACK_B'])

