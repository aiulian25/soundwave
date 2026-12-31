"""Audio admin"""

from django.contrib import admin, messages
from django.contrib.auth import get_user_model
from django.db import transaction
from audio.models import Audio, AudioProgress
from common.admin import PlaylistMemberAdmin
from user.account_lifecycle import remove_unreferenced_media


@admin.register(Audio)
class AudioAdmin(PlaylistMemberAdmin):
    """Audio admin"""
    membership_relation = 'playlist_items'
    list_display = ('title', 'channel_name', 'duration', 'published_date', 'play_count', 'has_lyrics')
    list_filter = ('channel_name', 'audio_format', 'published_date')
    search_fields = ('title', 'channel_name', 'youtube_id')
    readonly_fields = ('downloaded_date', 'play_count', 'last_played', 'downloaded', 'has_lyrics')

    def delete_model(self, request, obj):
        self.delete_queryset(request, Audio.objects.filter(pk=obj.pk))

    @transaction.atomic
    def delete_queryset(self, request, queryset):
        # Match listening delivery and history cleanup: lock owners before tracks.
        owners = get_user_model().objects.filter(pk__in=queryset.values('owner_id')).order_by('pk')
        locked = list(owners.select_for_update(no_key=True).values_list('pk', flat=True))
        queryset = queryset.filter(owner_id__in=locked)
        # Freeze the selection and capture current paths before the cascade.
        selected = Audio.objects.filter(pk__in=queryset.values('pk')).order_by('pk').select_for_update()
        rows = dict(selected.values_list('pk', 'file_path'))
        super().delete_queryset(request, Audio.objects.filter(pk__in=rows))
        paths = {name for name in rows.values() if name}

        def cleanup():
            _, errors = remove_unreferenced_media(paths)
            if errors:
                self.message_user(request, 'Tracks deleted. File cleanup is incomplete.', messages.WARNING)

        transaction.on_commit(cleanup)


@admin.register(AudioProgress)
class AudioProgressAdmin(admin.ModelAdmin):
    """Audio progress admin"""
    list_display = ('user', 'audio', 'position', 'completed', 'last_updated')
    list_filter = ('completed', 'last_updated')
    search_fields = ('user__username', 'audio__title')


# Import lyrics admin
from audio.admin_lyrics import *  # noqa

# Register segments (F3) — also ensures the model is imported at app load.
from audio.models_segments import AudioSegment  # noqa: E402


@admin.register(AudioSegment)
class AudioSegmentAdmin(admin.ModelAdmin):
    """Audio segment admin"""
    list_display = ('audio', 'order', 'title', 'start_seconds', 'end_seconds')
    search_fields = ('audio__title', 'title')

from audio import admin_artwork  # noqa: E402,F401
