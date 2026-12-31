"""FIX-012: provider diagnostics must be useful without retaining request data."""
import logging
from unittest import mock

import pylast
import requests
from django.test import SimpleTestCase

from audio.fanart_client import FanartClient
from audio.lastfm_client import LastFMClient


KEY = 'synthetic-key-marker+/?'
SECRET = 'synthetic-secret-marker'
LOOKUP = 'private-lookup-marker'
DETAIL = 'untrusted-error-detail'


class ProviderLoggingTests(SimpleTestCase):
    def setUp(self):
        self.fanart = FanartClient(api_key=KEY)
        self.network = self.enterContext(mock.patch('audio.lastfm_client.pylast.LastFMNetwork')).return_value
        self.lastfm = LastFMClient(api_key=KEY, api_secret=SECRET)
        # Let Requests prepare the real URL, but never open a connection.
        self.send = self.enterContext(mock.patch('requests.Session.send'))

    def respond(self, status, body=b'{}'):
        def respond_to(request, **kwargs):
            response = requests.Response()
            response.request = request
            response.url = request.url
            response.status_code = status
            response.reason = DETAIL
            response._content = body
            return response

        self.send.side_effect = respond_to

    def check_failure(self, call, fallback, provider, status, error_type, level=logging.ERROR):
        with self.assertLogs('audio', level='DEBUG') as captured:
            self.assertEqual(call(LOOKUP), fallback)

        self.assertEqual(len(captured.records), 1)
        record = captured.records[0]
        self.assertEqual(record.levelno, level)
        self.assertIsNone(record.exc_info)
        self.assertIsNone(record.exc_text)
        self.assertIsNone(record.stack_info)
        for value in ('synthetic-key-marker', SECRET, LOOKUP, DETAIL, 'api_key', 'https://'):
            self.assertNotIn(value, captured.output[0])
            self.assertNotIn(value, repr((record.msg, record.args)))
        for value in (provider, status, error_type):
            self.assertIn(value, record.getMessage())

    def keyed_lookups(self):
        return (
            (self.fanart.get_artist_images, None, 'Fanart.tv'),
            (self.fanart.get_album_images, None, 'Fanart.tv'),
            (self.lastfm._get_artist_images, [], 'Last.fm'),
        )

    def test_http_errors_do_not_log_the_prepared_url(self):
        self.respond(503)
        for call, fallback, provider in self.keyed_lookups():
            with self.subTest(call=call.__name__):
                self.check_failure(call, fallback, provider, '503', 'HTTPError')
                self.assertIn('api_key=synthetic-key-marker', self.send.call_args.args[0].url)

    def test_connection_errors_do_not_log_request_or_exception_details(self):
        def disconnect(request, **kwargs):
            raise requests.ConnectionError(f'{DETAIL} {request.url} {SECRET}', request=request)

        self.send.side_effect = disconnect
        for call, fallback, provider in self.keyed_lookups():
            with self.subTest(call=call.__name__):
                self.check_failure(call, fallback, provider, 'unavailable', 'ConnectionError')

    def test_fanart_not_found_remains_a_warning_without_the_identifier(self):
        self.respond(404)
        for call in (self.fanart.get_artist_images, self.fanart.get_album_images):
            with self.subTest(call=call.__name__):
                self.check_failure(call, None, 'Fanart.tv', '404', 'HTTPError', logging.WARNING)

    def test_missing_response_and_invalid_response_body_are_safe(self):
        self.send.side_effect = requests.HTTPError(DETAIL)
        self.check_failure(self.fanart.get_album_images, None, 'Fanart.tv', 'unavailable', 'HTTPError')
        self.respond(200, b'not json')
        self.check_failure(self.lastfm._get_artist_images, [], 'Last.fm', '200', 'JSONDecodeError')
        self.respond(503)
        self.check_failure(self.fanart.search_by_artist_name, None, 'MusicBrainz', '503', 'HTTPError')

    def test_pylast_failures_do_not_log_parameters_or_nested_errors(self):
        for lookup, call in (
            (self.network.get_track, lambda artist: self.lastfm.search_track(artist, LOOKUP)),
            (self.network.get_artist, self.lastfm.get_artist_info),
            (self.network.get_album, lambda artist: self.lastfm.get_album_info(artist, LOOKUP)),
        ):
            with self.subTest(lookup=lookup):
                lookup.side_effect = pylast.WSError(self.network, '6', f'{DETAIL} {SECRET}')
                self.check_failure(call, None, 'Last.fm', 'api-6', 'WSError', logging.WARNING)
                lookup.side_effect = pylast.NetworkError(self.network, requests.ConnectionError(SECRET))
                self.check_failure(call, None, 'Last.fm', 'unavailable', 'NetworkError')

    def test_lastfm_status_cannot_carry_raw_provider_text(self):
        self.network.get_artist.side_effect = pylast.WSError(self.network, SECRET, DETAIL)
        self.check_failure(self.lastfm.get_artist_info, None, 'Last.fm', 'unavailable', 'WSError', logging.WARNING)

    def test_artist_metadata_survives_an_image_lookup_error(self):
        artist = self.network.get_artist.return_value
        artist.get_name.return_value = LOOKUP
        artist.get_top_tags.return_value = []
        artist.get_similar.return_value = []
        self.respond(503)
        with self.assertLogs('audio.lastfm_client', 'ERROR') as captured:
            info = self.lastfm.get_artist_info(LOOKUP)
        self.assertEqual(info['name'], LOOKUP)
        self.assertNotIn('images', info)
        self.assertIn('503', captured.output[0])
        self.assertNotIn('synthetic-key-marker', captured.output[0])

    def test_valid_artwork_still_uses_provider_results(self):
        self.respond(200, b'{"artistthumb":[{"id":"a","url":"first"},{"id":"b","url":"best","likes":"5"}]}')
        self.assertEqual(self.fanart.get_best_artist_image(LOOKUP), 'best')
        self.respond(200, b'{"albums":{"id":{"albumcover":[{"id":"c","url":"cover"}]}}}')
        self.assertEqual(self.fanart.get_best_album_cover(LOOKUP), 'cover')
        self.respond(200, b'{"artist":{"image":[{"size":"large","#text":"image"}]}}')
        self.assertEqual(self.lastfm._get_artist_images(LOOKUP), [{'size': 'large', 'url': 'image'}])
