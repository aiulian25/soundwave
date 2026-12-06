"""Audit regression test 12: playlist, statistics and radio requests stay bounded in a large library.

Thousands of synthetic rows, no files. What is checked is what each request costs: the size
of its response, how many rows it turns into objects, and, on PostgreSQL, what the database
itself returned for every query the request sent.

Run: python manage.py test audio.tests.test_large_library --settings=config.settings_test
"""
from unittest import mock, skipUnless

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from audio.models import Audio
from audio.models_local import LocalAudio, LocalAudioPlaylist, LocalAudioPlaylistItem
from audio.radio_features import CANDIDATE_POOL_LIMIT, EVENLY_SAMPLED_SET_LIMIT
from audio.tests.test_local_library_scale import PLAYLISTS_URL, STATS_URL, playlist_of, tracks_for
from audio.tests.test_radio_sampling import make_library
from common.pagination import PAGE_SIZE
from user.models import Account

# Growing from two to three thousand keeps every count the same number of digits long, so a
# response that does not depend on the size of the library stays the same number of bytes.
TRACKS_AT_FIRST = 2000
TRACKS_ADDED = 1000
TRACK_SECONDS = 100
# Past the size up to which radio reads every key of a set. It reads one key more than that
# size to learn that a set is larger.
RADIO_LIBRARY_SIZE = EVENLY_SAMPLED_SET_LIMIT + 1000
MOST_KEYS_RADIO_READS_AT_ONCE = EVENLY_SAMPLED_SET_LIMIT + 1
RADIO_START_URL = '/api/radio/start/'
RADIO_NEXT_URL = '/api/radio/next/'
RANDOM_FALLBACK_REASON = 'Random from library'
NO_VARIETY = 0
LOCAL_TRACK_TABLE = LocalAudio._meta.db_table
AGGREGATE_NODE = 'Aggregate'
LIMIT_NODE = 'Limit'
RANDOM_SORT_KEY = 'random()'


def plan_nodes(plan):
    yield plan
    for child in plan.get('Plans', []):
        yield from plan_nodes(child)


def plans_of(queries):
    """How PostgreSQL ran each SELECT that was sent: its plan, with the rows really returned."""
    selects = [query['sql'] for query in queries if query['sql'].lstrip().upper().startswith('SELECT')]
    plans = []
    with connection.cursor() as cursor:
        for sql in selects:
            cursor.execute(f'EXPLAIN (ANALYZE, FORMAT JSON) {sql}')
            plans.append((sql, cursor.fetchone()[0][0]['Plan']))
    return plans


class LargeLibraryTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = Account.objects.create_user('large_u', 'large_u@test.local', 'Largepw_2026!')
        tracks = tracks_for(cls.owner, TRACKS_AT_FIRST, duration=TRACK_SECONDS)
        cls.playlist = playlist_of(cls.owner, tracks, title='Thousands')
        make_library(cls.owner, RADIO_LIBRARY_SIZE)
        cls.radio_seed = Audio.objects.filter(owner=cls.owner).order_by('pk').first()
        playlist_url = f'{PLAYLISTS_URL}{cls.playlist.pk}/'
        cls.playlist_urls = {
            'the playlist list': PLAYLISTS_URL,
            'one playlist': playlist_url,
            'a page of its items': f'{playlist_url}items/',
        }

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def start_radio_on_the_seed(self):
        body = {'mode': 'track', 'seed_youtube_id': self.radio_seed.youtube_id}
        self.assertEqual(self.client.post(RADIO_START_URL, body, format='json').status_code, 200)

    def start_radio_that_falls_back_to_the_whole_library(self):
        body = {'mode': 'favorites', 'variety_level': NO_VARIETY}
        Audio.objects.filter(owner=self.owner).update(play_count=5)
        self.assertEqual(self.client.post(RADIO_START_URL, body, format='json').status_code, 200)

    def next_radio_track(self):
        response = self.client.get(RADIO_NEXT_URL)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def queries_of(self, request):
        with CaptureQueriesContext(connection) as queries:
            request()
        return queries.captured_queries


class LargeLibraryResponseTests(LargeLibraryTestCase):
    def grow_the_library_and_the_playlist_by_half(self):
        added = tracks_for(self.owner, TRACKS_ADDED, duration=TRACK_SECONDS)[-TRACKS_ADDED:]
        LocalAudioPlaylistItem.objects.bulk_create(
            LocalAudioPlaylistItem(playlist=self.playlist, audio=track, position=TRACKS_AT_FIRST + number)
            for number, track in enumerate(added)
        )

    def response_sizes(self):
        urls = {**self.playlist_urls, 'the statistics': STATS_URL}
        return {name: len(self.client.get(url).content) for name, url in urls.items()}

    def rows_made_into_objects_by(self, request):
        watched = (LocalAudioPlaylistItem, LocalAudio, Audio)
        loaded = {}
        for model in watched:
            patcher = mock.patch.object(model, 'from_db', wraps=model.from_db)
            loaded[model] = patcher.start()
            self.addCleanup(patcher.stop)
        request()
        counts = {model.__name__: loaded[model].call_count for model in watched}
        for model in watched:
            loaded[model].reset_mock()
        return counts

    def test_responses_are_no_larger_after_the_library_and_the_playlist_grow_by_half(self):
        sizes_at_first = self.response_sizes()

        self.grow_the_library_and_the_playlist_by_half()

        self.assertEqual(self.playlist.items.count(), TRACKS_AT_FIRST + TRACKS_ADDED)
        self.assertEqual(self.response_sizes(), sizes_at_first)

    def test_a_playlist_of_thousands_is_answered_from_one_page_of_rows(self):
        for name, url in self.playlist_urls.items():
            with self.subTest(name):
                loaded = self.rows_made_into_objects_by(lambda: self.client.get(url))

                self.assertEqual(loaded['LocalAudioPlaylistItem'], PAGE_SIZE)
                self.assertLessEqual(loaded['LocalAudio'], PAGE_SIZE)

    def test_statistics_over_thousands_of_tracks_load_no_track(self):
        loaded = self.rows_made_into_objects_by(lambda: self.client.get(STATS_URL))

        self.assertEqual(loaded['LocalAudio'], 0)
        self.assertEqual(self.client.get(STATS_URL).json()['total_duration'], TRACKS_AT_FIRST * TRACK_SECONDS)

    def test_a_radio_pick_from_a_large_library_loads_a_bounded_number_of_tracks(self):
        self.start_radio_on_the_seed()
        from_the_seed = self.rows_made_into_objects_by(self.next_radio_track)
        self.start_radio_that_falls_back_to_the_whole_library()
        from_the_whole_library = self.rows_made_into_objects_by(
            lambda: self.assertEqual(self.next_radio_track()['reason'], RANDOM_FALLBACK_REASON)
        )

        self.assertLessEqual(from_the_seed['Audio'], CANDIDATE_POOL_LIMIT)
        self.assertLessEqual(from_the_whole_library['Audio'], CANDIDATE_POOL_LIMIT)


@skipUnless(connection.vendor == 'postgresql', 'The plans are read from PostgreSQL')
class LargeLibraryQueryPlanTests(LargeLibraryTestCase):
    def test_playlist_queries_return_no_more_than_a_page(self):
        for name, url in self.playlist_urls.items():
            with self.subTest(name):
                plans = plans_of(self.queries_of(lambda: self.client.get(url)))

                rows_returned = [plan['Actual Rows'] for _sql, plan in plans]
                self.assertTrue(plans)
                self.assertLessEqual(max(rows_returned), PAGE_SIZE)

    def test_a_page_of_items_is_cut_off_by_the_database(self):
        plans = plans_of(self.queries_of(lambda: self.client.get(self.playlist_urls['a page of its items'])))

        item_page_plans = [plan for _sql, plan in plans if plan['Actual Rows'] == PAGE_SIZE]
        self.assertEqual([plan['Node Type'] for plan in item_page_plans], [LIMIT_NODE])

    def test_statistics_are_aggregates_worked_out_by_the_database(self):
        plans = plans_of(self.queries_of(lambda: self.client.get(STATS_URL)))

        over_the_tracks = [plan for sql, plan in plans if LOCAL_TRACK_TABLE in sql]
        self.assertTrue(over_the_tracks)
        self.assertEqual({plan['Node Type'] for plan in over_the_tracks}, {AGGREGATE_NODE})
        self.assertEqual({plan['Actual Rows'] for plan in over_the_tracks}, {1})

    def test_radio_never_sorts_at_random_and_reads_a_bounded_number_of_rows(self):
        self.start_radio_on_the_seed()
        queries = self.queries_of(self.next_radio_track)
        self.start_radio_that_falls_back_to_the_whole_library()
        queries += self.queries_of(self.next_radio_track)

        plans = plans_of(queries)

        sort_keys = [key for _sql, plan in plans for node in plan_nodes(plan) for key in node.get('Sort Key', [])]
        self.assertEqual([key for key in sort_keys if RANDOM_SORT_KEY in key.lower()], [])
        self.assertLessEqual(max(plan['Actual Rows'] for _sql, plan in plans), MOST_KEYS_RADIO_READS_AT_ONCE)
