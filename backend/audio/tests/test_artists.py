"""Artist search and an artist's tracks, the lists behind exporting an artist in one go.

Run: python manage.py test audio.tests.test_artists --settings=config.settings_test
"""
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from audio.models import Audio
from user.models import Account

ARTISTS_URL = '/api/audio/artists/'
TRACKS_URL = '/api/audio/artists/tracks/'


class ArtistExportListTests(TestCase):
    def setUp(self):
        self.alice = Account.objects.create_user('alice_artists', 'alice_artists@test.local', 'Alicepw_2026!')
        self.bob = Account.objects.create_user('bob_artists', 'bob_artists@test.local', 'Bobpw_2026!')
        self.client = APIClient()
        self.client.force_authenticate(self.alice)

    def make_audio(self, owner, youtube_id, *, artist='', channel_name='Some Channel', file_path=None):
        return Audio.objects.create(
            owner=owner, youtube_id=youtube_id, title=youtube_id, channel_id='UC', channel_name=channel_name,
            duration=1, file_size=1, published_date=timezone.now(), artist=artist,
            file_path=f'{youtube_id}.m4a' if file_path is None else file_path,
        )

    def artists(self, term):
        response = self.client.get(ARTISTS_URL, {'q': term})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()['data']

    def track_ids(self, name):
        response = self.client.get(TRACKS_URL, {'name': name})
        self.assertEqual(response.status_code, 200, response.content)
        return [track['youtube_id'] for track in response.json()['data']]

    def test_a_track_without_an_artist_is_listed_under_its_channel(self):
        self.make_audio(self.alice, 'tagged', artist='Northwind Trio', channel_name='Uploads')
        self.make_audio(self.alice, 'untagged', channel_name='Northwind Trio')

        self.assertEqual(self.artists('north'), [{'name': 'Northwind Trio', 'track_count': 2}])
        self.assertEqual(self.track_ids('Northwind Trio'), ['tagged', 'untagged'])

    def test_only_the_requesters_tracks_that_have_a_file_count(self):
        self.make_audio(self.alice, 'mine', artist='Northwind Trio')
        self.make_audio(self.alice, 'not_downloaded', artist='Northwind Trio', file_path='')
        self.make_audio(self.bob, 'theirs', artist='Northwind Trio')

        self.assertEqual(self.artists('Northwind Trio'), [{'name': 'Northwind Trio', 'track_count': 1}])
        self.assertEqual(self.track_ids('Northwind Trio'), ['mine'])

    def test_tracks_are_matched_on_the_whole_artist_name(self):
        self.make_audio(self.alice, 'exact', artist='North')
        self.make_audio(self.alice, 'longer', artist='Northwind Trio')

        self.assertEqual(self.track_ids('North'), ['exact'])

    def test_nothing_is_listed_without_a_search_or_a_name(self):
        self.make_audio(self.alice, 'mine', artist='Northwind Trio')

        self.assertEqual(self.artists(''), [])
        self.assertEqual(self.client.get(TRACKS_URL).status_code, 400)

    def test_artist_pages_keep_ties_across_the_legacy_limit(self):
        self.make_audio(self.bob, 'other', artist='Band')
        Audio.objects.bulk_create([
            Audio(owner=self.alice, youtube_id=f'track{i}', title='Same', channel_id='UC',
                  channel_name='Band', duration=1, file_path='track.opus', file_size=1,
                  published_date=timezone.now())
            for i in range(5001)
        ])
        first = self.client.get(TRACKS_URL, {'name': 'Band'}).json()
        self.assertEqual(len(first['data']), 5000)
        self.assertEqual(first['count'], 5001)
        self.assertEqual(first['next'], 2)
        last = self.client.get(TRACKS_URL, {'name': 'Band', 'page': first['next']}).json()
        self.assertIsNone(last['next'])
        self.assertEqual([row['youtube_id'] for row in first['data'] + last['data']],
                         [f'track{i}' for i in range(5001)])
        for page in ('0', '-1', 'bad'):
            self.assertEqual(self.client.get(TRACKS_URL, {'name': 'Band', 'page': page}).status_code, 400)
