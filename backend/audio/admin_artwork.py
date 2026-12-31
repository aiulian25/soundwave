"""Optional operator views for artwork and provider-managed metadata."""
from django.contrib import admin
from django.db import transaction

from audio.models_artwork import ArtistInfo, Artwork, MusicMetadata, lock_artwork_publication


class ProviderAdmin(admin.ModelAdmin):
    """Only the documented actions may change provider data and media paths."""

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_readonly_fields(self, request, obj=None):
        return [field.name for field in self.model._meta.fields]

    def enqueue(self, request, queryset, task):
        count = 0
        for pk in queryset.values_list('pk', flat=True).iterator():
            task.delay(pk)
            count += 1
        self.message_user(request, f'Queued {count} jobs')


@admin.register(Artwork)
class ArtworkAdmin(ProviderAdmin):
    list_display = ('id', 'audio', 'channel', 'playlist', 'artwork_type', 'source', 'priority',
                    'is_primary', 'has_local_file', 'fetched_date')
    list_select_related = ('audio', 'channel', 'playlist')
    list_filter = ('artwork_type', 'source', 'is_primary', 'fetched_date')
    search_fields = ('audio__title', 'channel__channel_name', 'playlist__title', 'url')
    actions = ('download_artwork', 'set_as_primary')

    @admin.display(boolean=True, description='Local File')
    def has_local_file(self, obj):
        return bool(obj.local_path)

    @admin.action(permissions=['change'], description='Download selected artwork')
    def download_artwork(self, request, queryset):
        from audio.tasks_artwork import download_artwork
        self.enqueue(request, queryset.exclude(url=''), download_artwork)

    @admin.action(permissions=['change'], description='Set as primary')
    @transaction.atomic
    def set_as_primary(self, request, queryset):
        lock_artwork_publication()
        selected = set()
        for artwork in queryset.order_by('-priority', '-fetched_date', '-pk'):
            subjects = [(field, getattr(artwork, field)) for field in ('audio_id', 'channel_id', 'playlist_id')
                        if getattr(artwork, field) is not None]
            if len(subjects) != 1:
                continue
            field, pk = subjects[0]
            key = (field, pk, artwork.artwork_type)
            if key in selected:
                continue
            selected.add(key)
            group = Artwork.objects.filter(**{field: pk}, artwork_type=artwork.artwork_type)
            group.filter(is_primary=True).update(is_primary=False)
            group.filter(pk=artwork.pk).update(is_primary=True)
        self.message_user(request, f'Set {len(selected)} primary images')


@admin.register(MusicMetadata)
class MusicMetadataAdmin(ProviderAdmin):
    list_display = ('audio', 'album_name', 'album_artist', 'genre', 'release_year',
                    'play_count', 'listeners', 'last_updated')
    list_filter = ('genre', 'release_year', 'last_updated')
    search_fields = ('audio__title', 'album_name', 'album_artist', 'genre')
    ordering = ('-last_updated',)
    actions = ('fetch_from_lastfm', 'update_id3_tags')

    @admin.action(permissions=['change'], description='Fetch from Last.fm')
    def fetch_from_lastfm(self, request, queryset):
        from audio.tasks_artwork import fetch_metadata_for_audio
        self.enqueue(request, queryset, fetch_metadata_for_audio)

    @admin.action(permissions=['change'], description='Update ID3 tags')
    def update_id3_tags(self, request, queryset):
        from audio.tasks_artwork import update_id3_tags_from_metadata
        self.enqueue(request, queryset, update_id3_tags_from_metadata)


@admin.register(ArtistInfo)
class ArtistInfoAdmin(ProviderAdmin):
    list_display = ('channel', 'lastfm_listeners', 'lastfm_playcount', 'has_bio', 'tags_count', 'last_updated')
    list_filter = ('last_updated',)
    search_fields = ('channel__channel_name', 'bio', 'tags')
    ordering = ('-last_updated',)
    actions = ('fetch_from_lastfm',)

    @admin.display(boolean=True, description='Has Bio')
    def has_bio(self, obj):
        return bool(obj.bio)

    @admin.display(description='Tags')
    def tags_count(self, obj):
        return len(obj.tags or [])

    @admin.action(permissions=['change'], description='Fetch from Last.fm')
    def fetch_from_lastfm(self, request, queryset):
        from audio.tasks_artwork import fetch_artist_info
        self.enqueue(request, queryset, fetch_artist_info)
