"""AUD-06: a local playlist is reordered only by a complete order of its own items.

Run: python manage.py test audio.tests.test_local_playlist_reorder --settings=config.settings_test
"""
from unittest import mock

from django.db import DatabaseError
from django.test import TestCase
from rest_framework.test import APIClient

from audio.models_local import LocalAudio, LocalAudioPlaylist, LocalAudioPlaylistItem
from user.models import Account

UNKNOWN_ITEM_ID = 999_999


def playlist_of(owner, *titles):
    """A playlist holding one synthetic track per title, in that order. No file is written."""
    playlist = LocalAudioPlaylist.objects.create(owner=owner, title='Mix')
    for position, title in enumerate(titles):
        track = LocalAudio.objects.create(
            owner=owner, title=title, original_filename=f'{title}.mp3', file_size=1, file=f'local_audio/{title}.mp3',
        )
        LocalAudioPlaylistItem.objects.create(playlist=playlist, audio=track, position=position)
    return playlist


class LocalPlaylistReorderTests(TestCase):
    def setUp(self):
        self.owner = Account.objects.create_user('reorder_u', 'reorder_u@test.local', 'Reorderpw_2026!')
        stranger = Account.objects.create_user('reorder_s', 'reorder_s@test.local', 'Reorderpw_2026!')
        self.playlist = playlist_of(self.owner, 'first', 'second', 'third')
        self.first, self.second, self.third = self.item_ids()
        self.strangers_playlist = playlist_of(stranger, 'theirs')
        self.strangers_item = self.strangers_playlist.items.get().pk
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.client.raise_request_exception = False

    def item_ids(self):
        ordered = LocalAudioPlaylistItem.objects.filter(playlist=self.playlist).order_by('position', 'pk')
        return list(ordered.values_list('pk', flat=True))

    def positions(self):
        items = LocalAudioPlaylistItem.objects.filter(playlist=self.playlist).order_by('pk')
        return list(items.values_list('position', flat=True))

    def reorder(self, item_order, playlist=None):
        playlist = playlist or self.playlist
        return self.client.post(
            f'/api/audio/local-playlists/{playlist.pk}/reorder/', {'item_order': item_order}, format='json',
        )

    def assert_refused_and_unchanged(self, item_order):
        response = self.reorder(item_order)

        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn('error', response.json())
        self.assertEqual(self.item_ids(), [self.first, self.second, self.third])
        self.assertEqual(self.positions(), [0, 1, 2])

    def test_a_complete_order_is_applied(self):
        response = self.reorder([self.third, self.first, self.second])

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json(), {'message': 'Playlist reordered'})
        self.assertEqual(self.item_ids(), [self.third, self.first, self.second])
        self.assertEqual(sorted(self.positions()), [0, 1, 2])

    def test_ids_sent_as_text_are_still_understood(self):
        response = self.reorder([str(self.second), str(self.first), str(self.third)])

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.item_ids(), [self.second, self.first, self.third])

    def test_a_repeated_item_is_refused(self):
        self.assert_refused_and_unchanged([self.first, self.first, self.second])

    def test_a_repeated_item_in_a_short_list_is_refused(self):
        self.assert_refused_and_unchanged([self.first, self.first])

    def test_an_order_that_leaves_items_out_is_refused(self):
        self.assert_refused_and_unchanged([self.second])

    def test_an_unknown_item_is_refused(self):
        self.assert_refused_and_unchanged([self.first, self.second, UNKNOWN_ITEM_ID])

    def test_another_playlists_item_is_refused(self):
        self.assert_refused_and_unchanged([self.first, self.second, self.strangers_item])

    def test_an_extra_item_is_refused(self):
        self.assert_refused_and_unchanged([self.first, self.second, self.third, self.strangers_item])

    def test_anything_but_an_array_of_ids_is_refused(self):
        not_item_orders = (None, [], 'abc', 7, {'first': 0}, [self.first, 'second', self.third], [[self.first]], [True])
        for item_order in not_item_orders:
            with self.subTest(item_order=item_order):
                self.assert_refused_and_unchanged(item_order)

    def test_another_accounts_playlist_cannot_be_reordered(self):
        response = self.reorder([self.strangers_item], playlist=self.strangers_playlist)

        self.assertEqual(response.status_code, 404)

    def test_a_failed_write_leaves_the_order_as_it_was(self):
        failing_write = mock.patch.object(
            LocalAudioPlaylistItem.objects, 'bulk_update', side_effect=DatabaseError('synthetic'),
        )

        with failing_write:
            response = self.reorder([self.third, self.second, self.first])

        self.assertEqual(response.status_code, 500)
        self.assertEqual(self.item_ids(), [self.first, self.second, self.third])


class TwoItemReorderScenarioTests(TestCase):
    """The audit's designed test 4, step by step: A at position 0, B at position 1."""

    def setUp(self):
        owner = Account.objects.create_user('scenario_u', 'scenario_u@test.local', 'Reorderpw_2026!')
        stranger = Account.objects.create_user('scenario_s', 'scenario_s@test.local', 'Reorderpw_2026!')
        self.playlist = playlist_of(owner, 'a', 'b')
        self.item_a, self.item_b = self.playlist.items.order_by('position').values_list('pk', flat=True)
        self.another_playlists_item = playlist_of(stranger, 'theirs').items.get().pk
        self.client = APIClient()
        self.client.force_authenticate(owner)

    def positions(self):
        return dict(self.playlist.items.values_list('pk', 'position'))

    def reorder(self, item_order):
        return self.client.post(
            f'/api/audio/local-playlists/{self.playlist.pk}/reorder/', {'item_order': item_order}, format='json',
        )

    def test_invalid_orders_change_nothing_and_a_valid_one_then_applies(self):
        starting_positions = {self.item_a: 0, self.item_b: 1}
        self.assertEqual(self.positions(), starting_positions)
        invalid_orders = {
            'A twice': [self.item_a, self.item_a],
            'B alone': [self.item_b],
            'an unknown item': [UNKNOWN_ITEM_ID],
            'A with an unknown item': [self.item_a, UNKNOWN_ITEM_ID],
            "another playlist's item": [self.another_playlists_item],
            "A with another playlist's item": [self.item_a, self.another_playlists_item],
        }

        for description, item_order in invalid_orders.items():
            with self.subTest(description):
                response = self.reorder(item_order)

                self.assertEqual(response.status_code, 400, response.content)
                self.assertIn('error', response.json())
                self.assertEqual(self.positions(), starting_positions)

        response = self.reorder([self.item_b, self.item_a])

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.positions(), {self.item_b: 0, self.item_a: 1})
        self.assertEqual(sorted(self.positions().values()), [0, 1])
