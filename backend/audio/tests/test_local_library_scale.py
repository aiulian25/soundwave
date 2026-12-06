"""AUD-10: local library statistics and playlist responses stay bounded as the library grows.

Run: python manage.py test audio.tests.test_local_library_scale --settings=config.settings_test
"""
from unittest import mock

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from audio.models_local import LocalAudio, LocalAudioPlaylist, LocalAudioPlaylistItem
from common.pagination import PAGE_SIZE
from user.models import Account

PLAYLISTS_URL = '/api/audio/local-playlists/'
STATS_URL = '/api/audio/local-audio/stats/'
ITEMS_PAST_ONE_PAGE = PAGE_SIZE + 1
BYTES_PER_MB = 1024 * 1024


def tracks_for(owner, count, **fields):
    """Synthetic upload rows. No file is written."""
    defaults = {'file_size': BYTES_PER_MB, **fields}
    LocalAudio.objects.bulk_create(
        LocalAudio(
            owner=owner, title=f'track {number}', original_filename=f'{number}.mp3',
            file=f'local_audio/{owner.pk}_{number}.mp3', **defaults,
        )
        for number in range(count)
    )
    return list(LocalAudio.objects.filter(owner=owner).order_by('pk'))


def playlist_of(owner, tracks, title='Mix'):
    playlist = LocalAudioPlaylist.objects.create(owner=owner, title=title)
    LocalAudioPlaylistItem.objects.bulk_create(
        LocalAudioPlaylistItem(playlist=playlist, audio=track, position=position)
        for position, track in enumerate(tracks)
    )
    return playlist


class LocalLibraryScaleTestCase(TestCase):
    def setUp(self):
        self.owner = Account.objects.create_user('scale_u', 'scale_u@test.local', 'Scalepw_2026!')
        self.client = APIClient()
        self.client.force_authenticate(self.owner)


class LocalLibraryStatsTests(LocalLibraryScaleTestCase):
    def test_totals_are_added_up_without_loading_any_track(self):
        tracks_for(self.owner, 3, duration=100, artist='Same Artist', album='Same Album')
        LocalAudio.objects.filter(pk=LocalAudio.objects.first().pk).update(duration=None, is_favorite=True)

        with mock.patch.object(LocalAudio, 'from_db', wraps=LocalAudio.from_db) as loaded_track:
            stats = self.client.get(STATS_URL).json()

        loaded_track.assert_not_called()
        self.assertEqual(stats, {
            'total_files': 3,
            'total_artists': 1,
            'total_albums': 1,
            'total_duration': 200,
            'total_size_mb': 3.0,
            'favorites': 1,
        })

    def test_an_empty_library_has_zero_totals(self):
        stats = self.client.get(STATS_URL).json()

        self.assertEqual((stats['total_files'], stats['total_duration'], stats['total_size_mb']), (0, 0, 0))

    def test_another_accounts_tracks_are_not_counted(self):
        stranger = Account.objects.create_user('scale_s', 'scale_s@test.local', 'Scalepw_2026!')
        tracks_for(stranger, 2, duration=100)

        self.assertEqual(self.client.get(STATS_URL).json()['total_files'], 0)


class LocalPlaylistItemsTests(LocalLibraryScaleTestCase):
    def setUp(self):
        super().setUp()
        self.tracks = tracks_for(self.owner, ITEMS_PAST_ONE_PAGE)
        self.long_playlist = playlist_of(self.owner, self.tracks, title='Long')
        self.long_url = f'{PLAYLISTS_URL}{self.long_playlist.pk}/'

    def assert_first_page_of_the_long_playlist(self, playlist_data):
        self.assertEqual(len(playlist_data['items']), PAGE_SIZE)
        self.assertEqual(playlist_data['items_count'], ITEMS_PAST_ONE_PAGE)
        self.assertEqual([item['position'] for item in playlist_data['items']], list(range(PAGE_SIZE)))

    def test_a_long_playlist_is_returned_with_its_first_page_and_its_full_count(self):
        self.assert_first_page_of_the_long_playlist(self.client.get(self.long_url).json())

    def test_the_playlist_list_bounds_each_playlists_items_too(self):
        listed = self.client.get(PLAYLISTS_URL).json()['results']

        self.assertEqual(len(listed), 1)
        self.assert_first_page_of_the_long_playlist(listed[0])

    def test_saving_a_long_playlist_does_not_return_every_item(self):
        response = self.client.patch(self.long_url, {'title': 'Renamed'}, format='json')

        self.assertEqual(response.status_code, 200, response.content)
        self.assert_first_page_of_the_long_playlist(response.json())

    def test_every_item_can_be_read_a_page_at_a_time(self):
        first = self.client.get(f'{self.long_url}items/').json()
        second = self.client.get(f'{self.long_url}items/', {'page': first['next']}).json()

        self.assertEqual((len(first['data']), first['count'], first['next']), (PAGE_SIZE, ITEMS_PAST_ONE_PAGE, 2))
        self.assertEqual((len(second['data']), second['next']), (1, None))
        positions = [item['position'] for item in first['data'] + second['data']]
        self.assertEqual(positions, list(range(ITEMS_PAST_ONE_PAGE)))
        self.assertTrue(first['data'][0]['audio_data']['file_url'].startswith('http://testserver/'))

    def test_a_short_playlist_is_returned_whole(self):
        short_playlist = playlist_of(self.owner, self.tracks[:2], title='Short')

        playlist_data = self.client.get(f'{PLAYLISTS_URL}{short_playlist.pk}/').json()

        self.assertEqual([item['audio'] for item in playlist_data['items']], [track.pk for track in self.tracks[:2]])
        self.assertEqual(playlist_data['items_count'], 2)
        self.assertEqual(playlist_data['items'][0]['audio_data']['title'], self.tracks[0].title)

    def test_a_new_playlist_starts_with_no_items(self):
        created = self.client.post(PLAYLISTS_URL, {'title': 'Fresh'}, format='json').json()

        self.assertEqual((created['items'], created['items_count']), ([], 0))

    def test_another_accounts_playlist_items_cannot_be_read(self):
        stranger = Account.objects.create_user('scale_s', 'scale_s@test.local', 'Scalepw_2026!')
        theirs = playlist_of(stranger, tracks_for(stranger, 1))

        self.assertEqual(self.client.get(f'{PLAYLISTS_URL}{theirs.pk}/items/').status_code, 404)

    def test_listing_more_playlists_takes_no_more_queries(self):
        with CaptureQueriesContext(connection) as with_one_playlist:
            self.client.get(PLAYLISTS_URL)
        for number in range(3):
            playlist_of(self.owner, self.tracks[:3], title=f'Extra {number}')

        with CaptureQueriesContext(connection) as with_four_playlists:
            self.client.get(PLAYLISTS_URL)

        self.assertEqual(len(with_four_playlists), len(with_one_playlist))
