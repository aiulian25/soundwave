"""Playlist, channel, statistics and radio requests stay bounded in a large library.

Thousands of synthetic rows, no files. What is checked is what each request costs: the size
of its response, how many rows it turns into objects, and, on PostgreSQL, what the database
itself returned and how much work it performed inside each plan.

Run: python manage.py test audio.tests.test_large_library --settings=config.settings_test
"""
from datetime import timedelta
from unittest import mock, skipUnless

from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from audio.models import Audio
from audio.models_local import LocalAudio, LocalAudioPlaylist, LocalAudioPlaylistItem
from audio.radio_features import CANDIDATE_POOL_LIMIT, EVENLY_SAMPLED_SET_LIMIT
from audio.tests.test_local_library_scale import PLAYLISTS_URL, STATS_URL, playlist_of, tracks_for
from audio.tests.test_radio_sampling import make_library
from channel.models import Channel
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
# Keep response limits separate from work. Counts and window functions can read
# the full fixture. PostgreSQL 16 used up to 59 local-library and 328 radio
# blocks in the baseline. Allow headroom for different index and join choices.
LOCAL_WORK = {'max_rows': TRACKS_AT_FIRST, 'max_blocks': 512}
RADIO_WORK = {'max_rows': RADIO_LIBRARY_SIZE, 'max_blocks': 1024}


def plan_nodes(plan):
    yield plan
    for child in plan.get('Plans', []):
        yield from plan_nodes(child)


def assert_plan_work(case, plan, *, max_rows, max_blocks, max_bitmap_rows=None):
    for node in plan_nodes(plan):
        # PostgreSQL reports per-loop averages, including rows it discarded.
        # Count even empty probes so a repeated lookup can't appear free.
        rows = node['Actual Rows'] + sum(node.get(key, 0) for key in (
            'Rows Removed by Filter', 'Rows Removed by Join Filter', 'Rows Removed by Index Recheck',
        ))
        visits = max(1, rows) * node['Actual Loops']
        kind = node['Node Type']
        limit = max_bitmap_rows if kind == 'Bitmap Index Scan' and max_bitmap_rows is not None else max_rows
        case.assertLessEqual(visits, limit, f'{kind} row visits')

        # Block counters already include descendants and loops. Compare each
        # inclusive total independently, without adding parent and child counts.
        blocks = node['Shared Hit Blocks'] + node['Shared Read Blocks'] + sum(node.get(key, 0) for key in (
            'Local Hit Blocks', 'Local Read Blocks', 'Temp Read Blocks', 'Temp Written Blocks',
        ))
        case.assertLessEqual(blocks, max_blocks, f'{kind} buffer accesses')


class PlanWorkTests(SimpleTestCase):
    def test_a_small_limit_cannot_hide_expensive_child_work(self):
        scan = {'Node Type': 'Index Scan', 'Actual Rows': 2, 'Actual Loops': 1,
                'Shared Hit Blocks': 2, 'Shared Read Blocks': 1}
        plan = {**scan, 'Node Type': 'Limit', 'Plans': [scan]}
        assert_plan_work(self, plan, max_rows=10, max_blocks=5)
        for cost in (
            {'Actual Rows': 1000},
            {'Actual Loops': 6},
            {'Actual Rows': 0, 'Actual Loops': 1000},
            {'Rows Removed by Filter': 4, 'Actual Loops': 2},
            {'Rows Removed by Join Filter': 1000},
            {'Rows Removed by Index Recheck': 1000},
            {'Shared Read Blocks': 4},
            {'Temp Written Blocks': 3},
        ):
            with self.subTest(cost=cost), self.assertRaises(AssertionError):
                assert_plan_work(self, {**plan, 'Plans': [{**scan, **cost}]}, max_rows=10, max_blocks=5)


def plans_of(queries):
    """How PostgreSQL ran each SELECT that was sent: its plan, with the rows really returned."""
    selects = [query['sql'] for query in queries if query['sql'].lstrip().upper().startswith('SELECT')]
    plans = []
    with connection.cursor() as cursor:
        for sql in selects:
            cursor.execute(f'EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {sql}')
            plans.append((sql, cursor.fetchone()[0][0]['Plan']))
    return plans


class ChannelContentTests(TestCase):
    DETAIL = '/api/channel/UC_sample/'
    LIST = '/api/audio/list/'

    @classmethod
    def setUpTestData(cls):
        cls.owner = Account.objects.create_user('listener', 'listener@test.local')
        cls.other = Account.objects.create_user('second', 'second@test.local')
        Channel.objects.create(owner=cls.owner, channel_id='UC_sample', channel_name='Sample Channel')
        make_library(cls.other, 1)
        make_library(cls.owner, 1).update(channel_id='UC_same_name', youtube_id='unrelated')

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def test_empty_full_and_overflow_pages_are_scoped_and_share_one_order(self):
        empty = self.client.get(self.DETAIL, {'page': 1}).json()
        self.assertEqual((empty['audio_files'], empty['audio_count'], empty['next']), ([], 0, None))

        tracks = make_library(self.owner, 50).filter(channel_id='UC_sample')
        tracks.update(published_date=timezone.now() - timedelta(days=1))
        tied = list(tracks.order_by('pk').values_list('id', flat=True))
        full = self.client.get(self.DETAIL, {'page': 1}).json()
        self.assertEqual((full['audio_count'], full['next']), (50, None))
        self.assertEqual([row['id'] for row in full['audio_files']], tied)

        newest = Audio.objects.create(
            owner=self.owner, channel_id='UC_sample', channel_name='Renamed', youtube_id='new',
            title='New', duration=10, file_path='new.m4a', file_size=1, published_date=timezone.now(),
        )
        first = self.client.get(self.DETAIL, {'page': 1}).json()
        self.assertEqual((first['audio_version'], first['audio_count'], first['next']), (2, 51, 2))
        self.assertEqual((first['page'], first['page_size']), (1, 50))
        self.assertEqual(len(first['audio_files']), 50)
        last = self.client.get(self.LIST, {'channel': 'UC_sample', 'compact': 'true', 'page': first['next']}).json()
        self.assertEqual((last['count'], last['next']), (51, None))
        self.assertEqual([row['id'] for row in first['audio_files'] + last['data']], [newest.pk, *tied])
        self.assertEqual(self.client.get(self.DETAIL, {'page': 2}).json()['audio_files'], last['data'])
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.get(self.DETAIL, {'page': 1}).status_code, 404)

    def test_first_page_stays_small_with_thousands_of_tracks_and_large_details(self):
        tracks = make_library(self.owner, TRACKS_AT_FIRST).filter(channel_id='UC_sample')
        tracks.update(published_date=timezone.now())
        first_ids = list(tracks.order_by('pk').values_list('pk', flat=True)[:PAGE_SIZE])
        tracks.filter(pk__in=first_ids).update(
            description='D' * 8192, chapters=[{'title': 'A' * 8192}, {'title': 'B'}],
        )
        with mock.patch.object(Audio, 'from_db', wraps=Audio.from_db) as loaded:
            response = self.client.get(self.DETAIL, {'page': 1})
        self.assertEqual(loaded.call_count, PAGE_SIZE)
        self.assertLess(len(response.content), 64 * 1024)
        body = response.json()
        self.assertEqual(body['audio_count'], TRACKS_AT_FIRST)
        compact = self.client.get(self.LIST, {'channel': 'UC_sample', 'compact': 'true'}).json()
        self.assertEqual(body['audio_files'], compact['data'])
        for row in body['audio_files']:
            self.assertNotIn('description', row)
            self.assertNotIn('chapters', row)
            self.assertTrue(row['has_multiple_chapters'])
        second = self.client.get(self.DETAIL, {'page': 2}).json()
        self.assertFalse(second['audio_files'][0]['has_multiple_chapters'])

    def test_link_to_a_later_track_does_not_expand_or_reorder_the_page(self):
        tracks = make_library(self.owner, 101, description='Long mix').filter(channel_id='UC_sample')
        tracks.update(published_date=timezone.now())
        ids = list(tracks.order_by('pk').values_list('youtube_id', flat=True))
        with mock.patch.object(Audio, 'from_db', wraps=Audio.from_db) as loaded:
            body = self.client.get(self.DETAIL, {'page': 1, 'highlight': ids[-1]}).json()
        self.assertEqual([row['youtube_id'] for row in body['audio_files']], ids[:50])
        self.assertEqual(loaded.call_count, 51)
        self.assertEqual(body['highlighted_audio']['youtube_id'], ids[-1])
        self.assertNotIn('description', body['highlighted_audio'])
        for excluded in (ids[0], 'unrelated', f'SAMPLE_{self.other.pk}_0', 'bad\x00id'):
            body = self.client.get(self.DETAIL, {'page': 1, 'highlight': excluded}).json()
            self.assertIsNone(body.get('highlighted_audio'))

    def test_older_clients_and_regular_audio_list_keep_track_details(self):
        chapters = [{'title': 'First'}, {'title': 'Next'}]
        make_library(self.owner, 51, chapters=chapters, description='Long mix')
        for url in (self.DETAIL, '/api/v1/channel/UC_sample/'):
            legacy = self.client.get(url).json()
            self.assertEqual(legacy['audio_version'], 1)
            self.assertEqual(len(legacy['audio_files']), 51)
            self.assertEqual(legacy['audio_files'][0]['chapters'], chapters)
            self.assertEqual(len(self.client.get(url, {'page': 1}).json()['audio_files']), 50)
        regular = self.client.get(self.LIST, {'channel': 'UC_sample'}).json()['data'][0]
        self.assertEqual((regular['chapters'], regular['description']), (chapters, 'Long mix'))

    def test_out_of_range_pages_are_empty_without_a_database_offset(self):
        make_library(self.owner, 50)
        for url, items, count in ((self.LIST, 'data', 'count'), (self.DETAIL, 'audio_files', 'audio_count')):
            for page in (2, 10**18):
                with self.subTest(url=url, page=page), CaptureQueriesContext(connection) as queries:
                    response = self.client.get(url, {'channel': 'UC_sample', 'page': page})
                    self.assertEqual(response.status_code, 200)
                    body = response.json()
                    self.assertEqual((body[items], body[count], body['page'], body['next']), ([], 50, page, None))
                    self.assertFalse(any(' OFFSET ' in q['sql'].upper() for q in queries))
            for page in ('0', '-1', 'invalid'):
                self.assertEqual(self.client.get(url, {'page': page}).status_code, 400)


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
                for _sql, plan in plans:
                    assert_plan_work(self, plan, **LOCAL_WORK)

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
        for plan in over_the_tracks:
            assert_plan_work(self, plan, **LOCAL_WORK)

    def test_radio_never_sorts_at_random_and_reads_a_bounded_number_of_rows(self):
        self.start_radio_on_the_seed()
        seed_plans = plans_of(self.queries_of(self.next_radio_track))
        self.start_radio_that_falls_back_to_the_whole_library()
        fallback_plans = plans_of(self.queries_of(self.next_radio_track))

        self.assertTrue(seed_plans)
        self.assertTrue(fallback_plans)
        plans = seed_plans + fallback_plans
        sort_keys = [key for _sql, plan in plans for node in plan_nodes(plan) for key in node.get('Sort Key', [])]
        self.assertEqual([key for key in sort_keys if RANDOM_SORT_KEY in key.lower()], [])
        self.assertLessEqual(max(plan['Actual Rows'] for _sql, plan in plans), MOST_KEYS_RADIO_READS_AT_ONCE)
        for _sql, plan in seed_plans:
            assert_plan_work(self, plan, **RADIO_WORK)
        for _sql, plan in fallback_plans:
            # The fallback setup updates every track. A bitmap index can still
            # contain both versions even though only one is visible in the heap.
            assert_plan_work(self, plan, max_bitmap_rows=2 * RADIO_LIBRARY_SIZE, **RADIO_WORK)
