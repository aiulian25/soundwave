"""Artists in the requester's library, for exporting an artist's tracks in one go."""
from django.db.models import Count, Value
from django.db.models.functions import Coalesce, NullIf
from rest_framework import serializers, status
from rest_framework.response import Response

from audio.models import Audio
from common.pagination import paginated_response
from common.search import search_term
from common.views import ApiBaseView

# A track with no looked-up artist goes under its channel, as a single-track export names it.
ARTIST_NAME = Coalesce(NullIf('artist', Value('')), 'channel_name')
ARTIST_NAME_PARAMETER = 'name'
MAX_ARTISTS = 20
# Keep the original first page size for older clients.
MAX_ARTIST_TRACKS = 5000
TRACK_FIELDS = ('youtube_id', 'title', 'duration', 'audio_format', 'file_size')


class ExportableTracksView(ApiBaseView):
    def exportable_tracks(self):
        """The requester's tracks that have a file, each with the artist it is listed under."""
        return self.filter_owned(Audio.objects.exclude(file_path='')).annotate(artist_name=ARTIST_NAME)


class ArtistListView(ExportableTracksView):
    """Artists whose name contains the search text, largest first"""

    def get(self, request):
        term = search_term(request)
        if not term:
            return Response({'data': []})
        artists = (
            self.exportable_tracks()
            .filter(artist_name__icontains=term)
            .values('artist_name')
            .annotate(track_count=Count('pk'))
            .order_by('-track_count', 'artist_name')[:MAX_ARTISTS]
        )
        return Response({'data': [
            {'name': artist['artist_name'], 'track_count': artist['track_count']} for artist in artists
        ]})


class ArtistTrackSerializer(serializers.ModelSerializer):
    class Meta:
        model = Audio
        fields = TRACK_FIELDS


class ArtistTracksView(ExportableTracksView):
    """Every exportable track of one artist, by title"""

    def get(self, request):
        name = request.query_params.get(ARTIST_NAME_PARAMETER, '')
        if not name:
            return Response({'error': 'An artist name is required'}, status=status.HTTP_400_BAD_REQUEST)
        tracks = self.exportable_tracks().filter(artist_name=name).order_by('title', 'pk')
        return paginated_response(request, tracks.only(*TRACK_FIELDS), ArtistTrackSerializer,
                                  page_size=MAX_ARTIST_TRACKS)
