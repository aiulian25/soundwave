"""FIX-043: the periodic Last.fm lookups go to what still lacks metadata, and record what they found.

Run: python manage.py test audio.tests.test_metadata_enrichment --settings=config.settings_test
"""
from datetime import timedelta
from unittest import mock

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from audio.models import Audio
from audio.models_artwork import ArtistInfo, Artwork, MusicMetadata
from audio.tasks_artwork import (
    ENRICHMENT_RETRY_AFTER, auto_fetch_artist_info_batch, auto_fetch_artwork_batch, fetch_artist_info,
    fetch_metadata_for_audio,
)
from channel.models import Channel
from user.models import Account

TRACK_FETCH = 'audio.tasks_artwork.fetch_metadata_for_audio.delay'
ARTIST_FETCH = 'audio.tasks_artwork.fetch_artist_info.delay'
SEARCH_TRACK = 'audio.tasks_artwork.LastFMClient.search_track'
ARTIST_LOOKUP = 'audio.tasks_artwork.LastFMClient.get_artist_info'
TRACK_MATCH = {'url': 'https://www.last.fm/music/x/_/y', 'mbid': 'mbid-1', 'album': 'Album', 'tags': ['rock'], 'playcount': 5, 'listeners': 3}
ARTIST_MATCH = {'url': 'https://www.last.fm/music/x', 'mbid': 'mbid-2', 'bio': 'Bio', 'tags': ['rock'], 'listeners': 3, 'playcount': 5}
CONFIGURED = override_settings(LASTFM_API_KEY='test-key', LASTFM_API_SECRET='test-secret')


class EnrichmentFixtures(TestCase):
    def setUp(self):
        self.owner = Account.objects.create_user('enrich_u', 'enrich_u@test.local', 'Enrichpw_2026!')
        self.enterContext(mock.patch('audio.tasks_artwork.LastFMClient.__init__', return_value=None))
        self.enterContext(mock.patch('audio.tasks_artwork.LastFMClient.network', new=object(), create=True))
        self.enterContext(mock.patch('audio.tasks_artwork.fetch_artwork_for_audio.delay'))
        self.enterContext(mock.patch('audio.tasks_artwork.fetch_artist_artwork.delay'))
        self.enterContext(CONFIGURED)

    def track(self, youtube_id):
        return Audio.objects.create(
            owner=self.owner, youtube_id=youtube_id, title=youtube_id, channel_id='UC', channel_name='C',
            duration=1, file_path=f'{youtube_id}.m4a', file_size=1, published_date=timezone.now(),
        )

    def channel(self, channel_id):
        return Channel.objects.create(owner=self.owner, channel_id=channel_id, channel_name=channel_id)

    @staticmethod
    def attempted(model, long_ago=False, **fields):
        """A lookup recorded earlier; `long_ago` puts it past the wait before another try."""
        row = model.objects.create(**fields)
        if long_ago:
            model.objects.filter(pk=row.pk).update(last_updated=timezone.now() - ENRICHMENT_RETRY_AFTER - timedelta(days=1))
        return row

    @staticmethod
    def queued(dispatch):
        return [call.args[0] for call in dispatch.call_args_list]


class TrackEnrichmentTests(EnrichmentFixtures):
    def test_a_track_that_has_only_its_thumbnail_is_selected(self):
        track = self.track('THUMB_ONLY')
        Artwork.objects.create(audio=track, artwork_type='audio_thumbnail', source='youtube', url='https://example.test/t.jpg')

        with mock.patch(TRACK_FETCH) as dispatch:
            auto_fetch_artwork_batch()

        self.assertEqual(self.queued(dispatch), [track.id])

    def test_a_track_whose_metadata_was_fetched_is_skipped(self):
        done = self.track('DONE')
        self.attempted(MusicMetadata, long_ago=True, audio=done, metadata_fetched=True)

        with mock.patch(TRACK_FETCH) as dispatch:
            auto_fetch_artwork_batch()

        self.assertEqual(self.queued(dispatch), [])

    def test_a_match_is_stored_and_reported_as_fetched(self):
        track = self.track('MATCHED')

        with mock.patch(SEARCH_TRACK, return_value=TRACK_MATCH):
            fetch_metadata_for_audio(track.id)

        client = APIClient()
        client.force_authenticate(self.owner)
        reported = client.get(f'/api/audio/api/metadata/{track.id}/').json()
        self.assertTrue(reported['metadata_fetched'])
        self.assertEqual(reported['album_name'], 'Album')

    def test_a_miss_is_not_a_success_and_waits_before_it_is_tried_again(self):
        missed, later = self.track('MISSED'), self.track('LATER')

        with mock.patch(SEARCH_TRACK, return_value=None):
            fetch_metadata_for_audio(missed.id)
        with mock.patch(TRACK_FETCH) as dispatch:
            auto_fetch_artwork_batch(limit=1)

        self.assertFalse(MusicMetadata.objects.get(audio=missed).metadata_fetched)
        self.assertEqual(self.queued(dispatch), [later.id])

    def test_an_old_miss_is_tried_again_after_tracks_never_tried(self):
        missed, fresh = self.track('OLD_MISS'), self.track('NEVER_TRIED')
        self.attempted(MusicMetadata, long_ago=True, audio=missed)

        with mock.patch(TRACK_FETCH) as dispatch:
            auto_fetch_artwork_batch()

        self.assertEqual(self.queued(dispatch), [fresh.id, missed.id])

    def test_a_row_filled_in_by_an_earlier_release_is_marked_and_not_fetched_again(self):
        filled = self.track('FILLED')
        self.attempted(MusicMetadata, long_ago=True, audio=filled, lastfm_url=TRACK_MATCH['url'])

        with mock.patch(TRACK_FETCH) as dispatch:
            auto_fetch_artwork_batch()

        self.assertEqual(self.queued(dispatch), [])
        self.assertTrue(MusicMetadata.objects.get(audio=filled).metadata_fetched)

    def test_nothing_is_queued_or_looked_up_without_a_last_fm_key(self):
        track = self.track('NO_KEY')

        with override_settings(LASTFM_API_KEY='', LASTFM_API_SECRET=''), \
                mock.patch(TRACK_FETCH) as dispatch, mock.patch(SEARCH_TRACK) as search:
            auto_fetch_artwork_batch()
            fetch_metadata_for_audio(track.id)

        dispatch.assert_not_called()
        search.assert_not_called()
        self.assertFalse(MusicMetadata.objects.exists())


class ArtistEnrichmentTests(EnrichmentFixtures):
    def test_a_match_is_stored_and_reported_as_fetched(self):
        channel = self.channel('UC_MATCHED')

        with mock.patch(ARTIST_LOOKUP, return_value=ARTIST_MATCH):
            fetch_artist_info(channel.id)

        client = APIClient()
        client.force_authenticate(self.owner)
        reported = client.get(f'/api/audio/api/artist-info/{channel.id}/').json()
        self.assertTrue(reported['metadata_fetched'])
        self.assertEqual(reported['bio'], 'Bio')

    def test_a_miss_does_not_keep_later_channels_waiting(self):
        missed, later = self.channel('UC_MISSED'), self.channel('UC_LATER')

        with mock.patch(ARTIST_LOOKUP, return_value=None):
            fetch_artist_info(missed.id)
        with mock.patch(ARTIST_FETCH) as dispatch:
            auto_fetch_artist_info_batch(limit=1)

        self.assertFalse(ArtistInfo.objects.get(channel=missed).metadata_fetched)
        self.assertEqual(self.queued(dispatch), [later.id])

    def test_nothing_is_queued_without_a_last_fm_key(self):
        self.channel('UC_NO_KEY')

        with override_settings(LASTFM_API_KEY='', LASTFM_API_SECRET=''), mock.patch(ARTIST_FETCH) as dispatch:
            auto_fetch_artist_info_batch()

        dispatch.assert_not_called()


class ArtistArtworkIdentifierTests(EnrichmentFixtures):
    """FIX-044: the artist artwork lookup is given the artist's identifier, never the track's."""

    TRACK_ID = 'mbid-of-the-track'
    ARTIST_ID = 'mbid-of-the-artist'
    FANART_LOOKUP = 'audio.tasks_artwork.FanartClient.get_artist_images'

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch('audio.tasks_artwork.archive_track_artwork'))
        self.fanart = self.enterContext(mock.patch(self.FANART_LOOKUP, return_value=None))

    def fetch_artwork(self, track):
        from audio.tasks_artwork import fetch_artwork_for_audio

        with mock.patch(SEARCH_TRACK, return_value=None):
            fetch_artwork_for_audio(track.id)

    def test_a_match_stores_the_track_and_artist_identifiers_apart(self):
        track = self.track('TWO_IDS')

        with mock.patch(SEARCH_TRACK, return_value={**TRACK_MATCH, 'mbid': self.TRACK_ID, 'artist_mbid': self.ARTIST_ID}):
            fetch_metadata_for_audio(track.id)

        stored = MusicMetadata.objects.get(audio=track)
        self.assertEqual((stored.lastfm_mbid, stored.fanart_artist_id), (self.TRACK_ID, self.ARTIST_ID))

    def test_only_the_artist_identifier_reaches_the_artist_lookup(self):
        track = self.track('ARTIST_KNOWN')
        MusicMetadata.objects.create(audio=track, lastfm_mbid=self.TRACK_ID, fanart_artist_id=self.ARTIST_ID)

        self.fetch_artwork(track)

        self.fanart.assert_called_once_with(self.ARTIST_ID)

    def test_a_saved_track_identifier_is_not_used_when_the_artist_is_unknown(self):
        track = self.track('ARTIST_UNKNOWN')
        MusicMetadata.objects.create(audio=track, lastfm_mbid=self.TRACK_ID)

        self.fetch_artwork(track)

        self.fanart.assert_not_called()
        self.assertEqual(MusicMetadata.objects.get(audio=track).lastfm_mbid, self.TRACK_ID)

    def test_a_later_match_without_an_artist_identifier_keeps_the_one_already_known(self):
        track = self.track('KEEPS_ARTIST')
        MusicMetadata.objects.create(audio=track, fanart_artist_id=self.ARTIST_ID)

        with mock.patch(SEARCH_TRACK, return_value={**TRACK_MATCH, 'mbid': self.TRACK_ID}):
            fetch_metadata_for_audio(track.id)

        self.assertEqual(MusicMetadata.objects.get(audio=track).fanart_artist_id, self.ARTIST_ID)

    def test_channel_artwork_still_uses_the_channels_artist_identifier(self):
        from audio.tasks_artwork import fetch_artist_artwork

        channel = self.channel('UC_ARTIST')
        ArtistInfo.objects.create(channel=channel, lastfm_mbid=self.ARTIST_ID)

        with mock.patch(ARTIST_LOOKUP, return_value=None):
            fetch_artist_artwork(channel.id)

        self.fanart.assert_called_once_with(self.ARTIST_ID)


class LastFmTrackLookupTests(TestCase):
    """The track lookup names the recording and the artist separately."""

    def lookup(self, artist_identifier):
        from audio.lastfm_client import LastFMClient

        artist = mock.Mock()
        artist.get_name.return_value = 'Artist'
        artist.get_mbid.side_effect = artist_identifier
        track = mock.Mock()
        track.get_title.return_value = 'Title'
        track.get_artist.return_value = artist
        track.get_url.return_value = 'https://www.last.fm/music/x/_/y'
        track.get_duration.return_value = 0
        track.get_listener_count.return_value = 0
        track.get_playcount.return_value = 0
        track.get_top_tags.return_value = []
        track.get_album.return_value = None
        track.get_mbid.return_value = ArtistArtworkIdentifierTests.TRACK_ID
        client = LastFMClient.__new__(LastFMClient)
        client.network = mock.Mock()
        client.network.get_track.return_value = track
        with mock.patch.object(LastFMClient, '_get_track_images', return_value=None):
            return client.search_track('Artist', 'Title')

    def test_the_artist_identifier_is_returned_beside_the_tracks(self):
        found = self.lookup(lambda: ArtistArtworkIdentifierTests.ARTIST_ID)

        self.assertEqual(found['mbid'], ArtistArtworkIdentifierTests.TRACK_ID)
        self.assertEqual(found['artist_mbid'], ArtistArtworkIdentifierTests.ARTIST_ID)

    def test_a_track_whose_artist_has_no_identifier_is_still_found(self):
        for unavailable in (lambda: None, mock.Mock(side_effect=RuntimeError('no artist page'))):
            with self.subTest(unavailable):
                found = self.lookup(unavailable)

                self.assertEqual(found['mbid'], ArtistArtworkIdentifierTests.TRACK_ID)
                self.assertNotIn('artist_mbid', found)
