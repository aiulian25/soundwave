"""Channel URL patterns"""

from django.urls import path
from channel.views import (
    ChannelArtworkView, ChannelDetailView, ChannelListView, ChannelResumeView, ChannelSyncView,
)

urlpatterns = [
    path('', ChannelListView.as_view(), name='channel-list'),
    path('<str:channel_id>/sync/', ChannelSyncView.as_view(), name='channel-sync'),
    path('<str:channel_id>/resume/', ChannelResumeView.as_view(), name='channel-resume'),
    path('<str:channel_id>/artwork/', ChannelArtworkView.as_view(), name='channel-artwork'),
    path('<str:channel_id>/', ChannelDetailView.as_view(), name='channel-detail'),
]
