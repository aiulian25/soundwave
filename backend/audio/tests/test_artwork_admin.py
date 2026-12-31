from unittest.mock import patch

from django.contrib import admin
from django.contrib.auth.models import Permission
from django.test import TestCase, override_settings
from django.urls import path, reverse

from audio.models_artwork import ArtistInfo, Artwork, MusicMetadata
from channel.models import Channel
from playlist.models import Playlist
from playlist.tests import _make_audio
from user.models import Account

urlpatterns = [path('admin/', admin.site.urls)]


@override_settings(ROOT_URLCONF=__name__, ENABLE_DJANGO_ADMIN=True)
class ArtworkAdminTests(TestCase):
    def setUp(self):
        self.staff = Account.objects.create_user('manager', 'manager@example.test')
        self.staff.is_staff = True
        self.staff.save()
        self.client.force_login(self.staff)
        self.items = []
        for i in range(2):
            name = f'Subject{i}'
            audio = _make_audio(self.staff, f'video{i}', name)
            channel = Channel.objects.create(owner=self.staff, channel_id=f'UC{i}', channel_name=name)
            playlist = Playlist.objects.create(owner=self.staff, playlist_id=f'PL{i}', title=name)
            self.items.append((
                Artwork.objects.create(playlist=playlist, artwork_type='playlist_cover', source='manual',
                                       url='https://example.test/cover'),
                MusicMetadata.objects.create(audio=audio), ArtistInfo.objects.create(channel=channel),
            ))
        self.grant('view')

    def grant(self, action):
        for item in self.items[0]:
            self.staff.user_permissions.add(Permission.objects.get(
                content_type__app_label='audio', codename=f'{action}_{item._meta.model_name}',
            ))

    def url(self, item):
        return reverse(f'admin:audio_{item._meta.model_name}_changelist')

    def test_registered_search_and_detail(self):
        for item in self.items[0]:
            self.assertTrue(admin.site.is_registered(type(item)))
            response = self.client.get(self.url(item), {'q': 'Subject0'})
            self.assertEqual(list(response.context['cl'].result_list), [item])
            detail = reverse(f'admin:audio_{item._meta.model_name}_change', args=[item.pk])
            self.assertEqual(self.client.get(detail).status_code, 200)

    def test_actions_require_change_and_dispatch_selected_only(self):
        artwork, metadata, artist = self.items[0]
        for allowed in (False, True):
            if allowed:
                self.grant('change')
            for item, action, task in (
                (artwork, 'download_artwork', 'download_artwork'),
                (metadata, 'fetch_from_lastfm', 'fetch_metadata_for_audio'),
                (metadata, 'update_id3_tags', 'update_id3_tags_from_metadata'),
                (artist, 'fetch_from_lastfm', 'fetch_artist_info'),
            ):
                with patch(f'audio.tasks_artwork.{task}.delay') as delay:
                    response = self.client.post(self.url(item), {'action': action, '_selected_action': item.pk})
                    if allowed:
                        self.assertEqual(response.status_code, 302)
                        delay.assert_called_once_with(item.pk)
                    else:
                        delay.assert_not_called()

    def test_primary_is_scoped_to_playlist_and_type(self):
        target, other = self.items[0][0], self.items[1][0]
        old = Artwork.objects.create(playlist=target.playlist, artwork_type=target.artwork_type, is_primary=True)
        alternate = Artwork.objects.create(playlist=target.playlist, artwork_type='album_cover', is_primary=True)
        Artwork.objects.filter(pk=other.pk).update(is_primary=True)
        for allowed in (False, True):
            if allowed:
                self.grant('change')
            self.client.post(self.url(target), {'action': 'set_as_primary', '_selected_action': target.pk})
            self.assertCountEqual(Artwork.objects.filter(is_primary=True), [target if allowed else old, alternate, other])
