"""Repair stale playlist totals left by older restores."""

from django.core.management.base import BaseCommand

from playlist.models import SAME_OWNER, Playlist, PlaylistItem


BATCH_SIZE = 100


class Command(BaseCommand):
    help = 'Report owner mismatches, then recount owned playlist members. Dry run unless --apply.'

    def add_arguments(self, parser):
        parser.add_argument('--owner', help='Limit the recount to this username.')
        parser.add_argument('--apply', action='store_true', help='Save corrected counts.')

    def handle(self, *args, **options):
        playlists = Playlist.objects.order_by('pk')
        if options['owner'] is not None:
            playlists = playlists.filter(owner__username=options['owner'])
        # Report every mismatch in scope before writing even the first corrected count.
        mismatches = PlaylistItem.objects.filter(playlist__in=playlists).exclude(SAME_OWNER).order_by('pk')
        for item, playlist, audio, owner, track_owner in mismatches.values_list(
            'pk', 'playlist_id', 'audio_id', 'playlist__owner_id', 'audio__owner_id',
        ).iterator(chunk_size=BATCH_SIZE):
            self.stdout.write(
                f'Owner mismatch: membership_id={item} playlist_id={playlist} audio_id={audio} '
                f'playlist_owner_id={owner} audio_owner_id={track_owner}'
            )
        ids = playlists.values_list('pk', 'owner_id')
        changed = 0
        remaining = ids
        while batch := list(remaining[:BATCH_SIZE]):
            for pk, owner_id in batch:
                if Playlist.recount(pk, owner_id, apply=options['apply']):
                    changed += 1
            remaining = ids.filter(pk__gt=batch[-1][0])
        action = 'Updated' if options['apply'] else 'Would update'
        self.stdout.write(f'{action} {changed} playlist(s).')
