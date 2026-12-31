"""Audio URL patterns"""

from django.urls import path, include
from rest_framework.routers import DefaultRouter
from audio.views import (
    AudioListView,
    AudioDetailView,
    AudioPlayerView,
    AudioProgressView,
    AudioDownloadView,
    AudioExportView,
    ExportArtworkView,
    MetadataSearchView,
    MetadataApplyView,
    MetadataAutoFetchView,
    ArtworkProxyView,
)
from audio.views_artists import ArtistListView, ArtistTracksView
from audio.views_lyrics import LyricsViewSet, LyricsCacheViewSet, LyricsDownloadView, LyricsUploadView
from audio.views_recommendations import AudioRecommendationsView, AudioSimilarTracksView
from audio.views_segments import AudioSplitView, AudioSegmentsView

# Create router for ViewSets
router = DefaultRouter()
router.register(r'lyrics', LyricsViewSet, basename='lyrics')
router.register(r'lyrics-cache', LyricsCacheViewSet, basename='lyrics-cache')

urlpatterns = [
    # Concrete namespaces first: `<str:youtube_id>/` below matches any single word, so
    # anything after it is unreachable. Every first segment here must be in
    # audio.storage_service.RESERVED_AUDIO_IDS.
    # Local audio endpoints
    path('', include('audio.urls_local')),
    # Artwork and metadata endpoints
    path('api/', include('audio.urls_artwork')),
    # Include router URLs for batch operations
    path('', include(router.urls)),
    # YouTube audio endpoints (specific paths first)
    path('list/', AudioListView.as_view(), name='audio-list'),
    path('artists/', ArtistListView.as_view(), name='audio-artists'),
    path('artists/tracks/', ArtistTracksView.as_view(), name='audio-artist-tracks'),
    path('<str:youtube_id>/player/', AudioPlayerView.as_view(), name='audio-player'),
    path('<str:youtube_id>/progress/', AudioProgressView.as_view(), name='audio-progress'),
    path('<str:youtube_id>/download/', AudioDownloadView.as_view(), name='audio-download'),
    path('<str:youtube_id>/export/', AudioExportView.as_view(), name='audio-export'),
    path('<str:youtube_id>/artwork/<int:artwork_id>/', ExportArtworkView.as_view(), name='export-artwork'),
    path('<str:youtube_id>/artwork/', ArtworkProxyView.as_view(), name='audio-artwork'),
    path('<str:youtube_id>/recommendations/', AudioRecommendationsView.as_view(), name='audio-recommendations'),
    path('<str:youtube_id>/similar/', AudioSimilarTracksView.as_view(), name='audio-similar'),
    # Split a long mix into segments (F3)
    path('<str:youtube_id>/split/', AudioSplitView.as_view(), name='audio-split'),
    path('<str:youtube_id>/segments/', AudioSegmentsView.as_view(), name='audio-segments'),
    # Metadata endpoints
    path('<str:youtube_id>/metadata/search/', MetadataSearchView.as_view(), name='audio-metadata-search'),
    path('<str:youtube_id>/metadata/apply/', MetadataApplyView.as_view(), name='audio-metadata-apply'),
    path('<str:youtube_id>/metadata/auto/', MetadataAutoFetchView.as_view(), name='audio-metadata-auto'),
    # Lyrics endpoints - specific paths first, then generic
    path('<str:youtube_id>/lyrics/fetch/', LyricsViewSet.as_view({
        'post': 'fetch',
    }), name='audio-lyrics-fetch'),
    path('<str:youtube_id>/lyrics/suggestions/', LyricsViewSet.as_view({
        'get': 'suggestions',
    }), name='audio-lyrics-suggestions'),
    path('<str:youtube_id>/lyrics/apply/', LyricsViewSet.as_view({
        'post': 'apply_suggestion',
    }), name='audio-lyrics-apply'),
    path('<str:youtube_id>/lyrics/timing/', LyricsViewSet.as_view({
        'post': 'timing',
    }), name='audio-lyrics-timing'),
    path('<str:youtube_id>/lyrics/upload/', LyricsUploadView.as_view(), name='audio-lyrics-upload'),
    path('<str:youtube_id>/lyrics/download/', LyricsDownloadView.as_view(), name='audio-lyrics-download'),
    path('<str:youtube_id>/lyrics/', LyricsViewSet.as_view({
        'get': 'retrieve',
        'put': 'update_lyrics',
        'patch': 'update_lyrics',
        'delete': 'delete_lyrics',
    }), name='audio-lyrics'),
    path('<str:youtube_id>/', AudioDetailView.as_view(), name='audio-detail'),
]
