"""AUD-07: tracks added to a local playlist each get their own position, also when added at once.

Run: python manage.py test audio.tests.test_local_playlist_append --settings=config.settings_test
"""
import threading
from unittest import mock, skipUnless

from django.db import connection, connections
from django.test import TestCase, TransactionTestCase
from rest_framework.test import APIClient

from audio.models_local import LocalAudio, LocalAudioPlaylist, LocalAudioPlaylistItem
from user.models import Account


def track_of(owner, title):
    """A synthetic upload row. No file is written."""
    return LocalAudio.objects.create(
        owner=owner, title=title, original_filename=f'{title}.mp3', file_size=1, file=f'local_audio/{title}.mp3',
    )


def add_to_playlist(client, playlist, track):
    return client.post(f'/api/audio/local-playlists/{playlist.pk}/add_item/', {'audio_id': track.pk}, format='json')


def positions_in(playlist):
    return sorted(LocalAudioPlaylistItem.objects.filter(playlist=playlist).values_list('position', flat=True))


class AppendToLocalPlaylistTests(TestCase):
    def setUp(self):
        self.owner = Account.objects.create_user('append_u', 'append_u@test.local', 'Appendpw_2026!')
        self.playlist = LocalAudioPlaylist.objects.create(owner=self.owner, title='Mix')
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def test_tracks_are_added_one_after_another(self):
        for title in ('first', 'second', 'third'):
            response = add_to_playlist(self.client, self.playlist, track_of(self.owner, title))
            self.assertEqual(response.status_code, 201, response.content)

        self.assertEqual(positions_in(self.playlist), [0, 1, 2])

    def test_a_new_track_goes_after_the_last_one_even_when_positions_have_gaps(self):
        LocalAudioPlaylistItem.objects.create(playlist=self.playlist, audio=track_of(self.owner, 'kept'), position=7)

        response = add_to_playlist(self.client, self.playlist, track_of(self.owner, 'added'))

        self.assertEqual(response.json()['position'], 8)

    def test_a_track_already_in_the_playlist_is_refused_and_keeps_its_place(self):
        track = track_of(self.owner, 'once')
        add_to_playlist(self.client, self.playlist, track)

        response = add_to_playlist(self.client, self.playlist, track)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(positions_in(self.playlist), [0])

    def test_an_unknown_track_is_not_found(self):
        stranger = Account.objects.create_user('append_s', 'append_s@test.local', 'Appendpw_2026!')

        response = add_to_playlist(self.client, self.playlist, track_of(stranger, 'theirs'))

        self.assertEqual(response.status_code, 404)
        self.assertEqual(positions_in(self.playlist), [])


@skipUnless(connection.vendor == 'postgresql', 'SQLite has no row locks to race on')
class ConcurrentAppendTests(TransactionTestCase):
    # Long enough for both requests to have read the last position if nothing makes them take turns.
    OVERLAP_WAIT_SECONDS = 2

    def test_two_tracks_added_at_once_get_different_positions(self):
        owner = Account.objects.create_user('race_append', 'race_append@test.local', 'Appendpw_2026!')
        playlist = LocalAudioPlaylist.objects.create(owner=owner, title='Mix')
        LocalAudioPlaylistItem.objects.create(playlist=playlist, audio=track_of(owner, 'already_there'), position=0)
        tracks = [track_of(owner, 'added_a'), track_of(owner, 'added_b')]
        both_ready_to_insert = threading.Barrier(2)
        insert_item = LocalAudioPlaylistItem.objects.get_or_create
        statuses = []

        def insert_once_the_other_request_is_ready_too(**fields):
            try:
                both_ready_to_insert.wait(timeout=self.OVERLAP_WAIT_SECONDS)
            except threading.BrokenBarrierError:
                pass
            return insert_item(**fields)

        def add(track):
            try:
                client = APIClient()
                client.force_authenticate(user=owner)
                statuses.append(add_to_playlist(client, playlist, track).status_code)
            finally:
                connections.close_all()

        with mock.patch.object(
            LocalAudioPlaylistItem.objects, 'get_or_create', side_effect=insert_once_the_other_request_is_ready_too,
        ):
            threads = [threading.Thread(target=add, args=(track,)) for track in tracks]
            [thread.start() for thread in threads]
            [thread.join() for thread in threads]

        self.assertEqual(statuses, [201, 201])
        self.assertEqual(positions_in(playlist), [0, 1, 2])
        added = LocalAudioPlaylistItem.objects.filter(playlist=playlist, audio__in=tracks)
        self.assertEqual(sorted(added.values_list('audio_id', flat=True)), sorted(track.pk for track in tracks))
        self.assertEqual(sorted(added.values_list('position', flat=True)), [1, 2])
