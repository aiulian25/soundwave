"""AUD-11: radio picks random tracks from a bounded pool, never by ordering the whole library.

Run: python manage.py test audio.tests.test_radio_sampling --settings=config.settings_test
"""
from unittest import mock

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from audio.models import Audio
from audio.radio_features import random_row, random_sample
from user.models import Account

LIBRARY_SIZE = 10
SMALL_POOL = 3
FULL_VARIETY = 100
NO_VARIETY = 0
RANDOM_ORDER_SQL = ('RANDOM()', 'RAND()')


def make_library(owner, size=LIBRARY_SIZE, **fields):
    Audio.objects.bulk_create(
        Audio(
            owner=owner, youtube_id=f'SAMPLE_{owner.pk}_{number}', title=f'Track {number}', channel_id='UC_sample',
            channel_name='Sample Channel', duration=180, file_path=f'sample_{number}.m4a', file_size=1,
            published_date=timezone.now(), **fields,
        )
        for number in range(size)
    )
    return Audio.objects.filter(owner=owner)


class RandomSampleTests(TestCase):
    def setUp(self):
        self.owner = Account.objects.create_user('sample_u', 'sample_u@test.local', 'Samplepw_2026!')
        self.library = make_library(self.owner)
        self.keys = sorted(self.library.values_list('pk', flat=True))

    def test_the_rows_picked_are_different_rows_of_the_queryset(self):
        picked = random_sample(self.library, 4)

        picked_keys = [track.pk for track in picked]
        self.assertEqual(len(set(picked_keys)), 4)
        self.assertTrue(set(picked_keys) <= set(self.keys))

    def test_a_set_smaller_than_the_number_asked_for_is_returned_whole(self):
        picked = random_sample(self.library, LIBRARY_SIZE + 5)

        self.assertEqual(sorted(track.pk for track in picked), self.keys)

    def test_an_empty_set_gives_nothing(self):
        nothing = self.library.filter(title='no such track')

        self.assertEqual(random_sample(nothing, 3), [])
        self.assertIsNone(random_row(nothing))

    def test_rows_outside_the_queryset_are_never_picked(self):
        stranger = Account.objects.create_user('sample_s', 'sample_s@test.local', 'Samplepw_2026!')
        make_library(stranger)
        favourite_key = self.keys[0]
        Audio.objects.filter(pk=favourite_key).update(is_favorite=True)

        picked = random_sample(self.library.filter(is_favorite=True), 5)

        self.assertEqual([track.pk for track in picked], [favourite_key])

    def test_a_set_within_the_even_sampling_limit_can_give_any_of_its_rows(self):
        with mock.patch('audio.radio_features.CANDIDATE_POOL_LIMIT', SMALL_POOL):
            picked = random_sample(self.library, LIBRARY_SIZE)

        self.assertEqual(sorted(track.pk for track in picked), self.keys)

    def test_a_pool_smaller_than_the_set_starts_anywhere_and_wraps_round(self):
        pools = []
        for starting_key in self.keys:
            with mock.patch('audio.radio_features.CANDIDATE_POOL_LIMIT', SMALL_POOL), \
                    mock.patch('audio.radio_features.EVENLY_SAMPLED_SET_LIMIT', SMALL_POOL), \
                    mock.patch('audio.radio_features.random.randint', return_value=starting_key):
                pools.append(sorted(track.pk for track in random_sample(self.library, SMALL_POOL)))

        position_of = {key: position for position, key in enumerate(self.keys)}
        for starting_key, pool in zip(self.keys, pools):
            expected_positions = sorted(
                (position_of[starting_key] + step) % LIBRARY_SIZE for step in range(SMALL_POOL)
            )
            self.assertEqual([position_of[key] for key in pool], expected_positions)
        self.assertEqual({key for pool in pools for key in pool}, set(self.keys))

    def test_one_random_row_is_a_row_of_the_queryset(self):
        self.assertIn(random_row(self.library).pk, self.keys)


class RadioRequestsNeverOrderTheLibraryAtRandomTests(TestCase):
    MODES_WITHOUT_A_SEED = ('favorites', 'discovery', 'recent')

    def setUp(self):
        self.owner = Account.objects.create_user('radio_sample_u', 'radio_sample_u@test.local', 'Samplepw_2026!')
        make_library(self.owner, is_favorite=True)
        self.seed = Audio.objects.filter(owner=self.owner).order_by('pk').first()
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def start(self, mode, variety_level=FULL_VARIETY, **seed):
        body = {'mode': mode, 'variety_level': variety_level, **seed}
        return self.client.post('/api/radio/start/', body, format='json')

    def assert_no_random_ordering(self, queries):
        random_order_queries = [
            query['sql'] for query in queries if any(marker in query['sql'].upper() for marker in RANDOM_ORDER_SQL)
        ]
        self.assertEqual(random_order_queries, [])

    def test_starting_and_continuing_each_mode_sends_no_random_order_query(self):
        starts = [(mode, {}) for mode in self.MODES_WITHOUT_A_SEED]
        starts.append(('track', {'seed_youtube_id': self.seed.youtube_id}))
        for mode, seed in starts:
            with self.subTest(mode=mode), CaptureQueriesContext(connection) as queries:
                self.assertEqual(self.start(mode, **seed).status_code, 200)
                for _ in range(3):
                    next_track = self.client.get('/api/radio/next/')
                    self.assertEqual(next_track.status_code, 200, next_track.content)

            self.assert_no_random_ordering(queries.captured_queries)

    def test_the_fallback_picks_from_the_library_without_a_random_order_query(self):
        Audio.objects.filter(owner=self.owner).update(is_favorite=False, play_count=5)
        self.assertEqual(self.start('favorites', variety_level=NO_VARIETY).status_code, 200)

        with CaptureQueriesContext(connection) as queries:
            next_track = self.client.get('/api/radio/next/')

        self.assertEqual(next_track.json()['reason'], 'Random from library')
        self.assert_no_random_ordering(queries.captured_queries)

    def test_a_session_never_repeats_a_track_while_others_remain(self):
        self.assertEqual(self.start('favorites').status_code, 200)

        heard = [self.client.get('/api/radio/next/').json()['track']['youtube_id'] for _ in range(LIBRARY_SIZE - 1)]

        self.assertEqual(len(set(heard)), LIBRARY_SIZE - 1)
