"""Playlist admin"""

from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import get_object_or_404

from audio.models import Audio
from common.admin import PlaylistMemberAdmin
from playlist.models import Playlist, PlaylistItem
from playlist.models_smart import SmartPlaylist, SmartPlaylistRule


@admin.register(Playlist)
class PlaylistAdmin(PlaylistMemberAdmin):
    """Playlist admin"""
    membership_relation = 'items'
    list_display = ('title', 'playlist_type', 'subscribed', 'created_date')
    list_filter = ('playlist_type', 'subscribed')
    search_fields = ('title', 'playlist_id')


@admin.register(PlaylistItem)
class PlaylistItemAdmin(admin.ModelAdmin):
    """Playlist item admin"""
    list_display = ('playlist', 'audio', 'position', 'added_date')
    list_filter = ('playlist', 'added_date')

    @transaction.atomic
    def save_model(self, request, obj, form, change):
        # Lock both ends of a move in the same order as other playlist writers.
        ids = {obj.playlist_id}
        if change:
            ids.add(form.initial['playlist'])
        playlists = Playlist.objects.select_for_update().filter(pk__in=ids).order_by('pk')
        locked = {playlist.pk: playlist for playlist in playlists}
        if change:
            get_object_or_404(PlaylistItem, pk=obj.pk, playlist_id=form.initial['playlist'])
        audio = get_object_or_404(Audio.objects.select_for_update().only('owner_id'), pk=obj.audio_id)
        if locked.keys() != ids or locked[obj.playlist_id].owner_id != audio.owner_id:
            raise PermissionDenied('Playlist or track ownership changed. Reload the form.')

        super().save_model(request, obj, form, change)
        for playlist in locked.values():
            playlist.refresh_local_counts()


class SmartPlaylistRuleInline(admin.TabularInline):
    """Inline for smart playlist rules"""
    model = SmartPlaylistRule
    extra = 1
    ordering = ['order']


@admin.register(SmartPlaylist)
class SmartPlaylistAdmin(admin.ModelAdmin):
    """Smart playlist admin"""
    list_display = ('name', 'owner', 'is_system', 'preset_type', 'match_mode', 'order_by', 'limit', 'cached_count', 'created_date')
    list_filter = ('is_system', 'preset_type', 'match_mode', 'order_by')
    search_fields = ('name', 'description', 'owner__username')
    readonly_fields = ('cached_count', 'cache_updated', 'created_date', 'last_updated')
    inlines = [SmartPlaylistRuleInline]


@admin.register(SmartPlaylistRule)
class SmartPlaylistRuleAdmin(admin.ModelAdmin):
    """Smart playlist rule admin"""
    list_display = ('smart_playlist', 'field', 'operator', 'value', 'order')
    list_filter = ('field', 'operator')
    search_fields = ('smart_playlist__name', 'value')
