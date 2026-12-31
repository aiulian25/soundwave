"""Read-only inventory of historical cross-owner playlist rows."""
from django.core.management.base import BaseCommand
from django.db.models import F

from audio.models_local import LocalAudioPlaylistItem


class Command(BaseCommand):
    help = 'List mismatched local playlist memberships by ID without changing any data.'

    def handle(self, **options):
        fields = ('id', 'playlist_id', 'playlist__owner_id', 'audio_id', 'audio__owner_id')
        rows = LocalAudioPlaylistItem.objects.exclude(audio__owner_id=F('playlist__owner_id'))
        self.stdout.write(','.join(fields))
        for row in rows.order_by('pk').values_list(*fields).iterator():
            self.stdout.write(','.join(map(str, row)))
