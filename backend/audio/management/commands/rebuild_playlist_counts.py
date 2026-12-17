"""Repair stale playlist totals left by older restores."""

from django.core.management.base import BaseCommand

from playlist.models import Playlist


BATCH_SIZE = 100


class Command(BaseCommand):
    help = 'Recount local playlist files and custom memberships. Dry run unless --apply.'

    def add_arguments(self, parser):
        parser.add_argument('--owner', help='Limit the recount to this username.')
        parser.add_argument('--apply', action='store_true', help='Save corrected counts.')

    def handle(self, *args, **options):
        playlists = Playlist.objects.order_by('pk')
        if options['owner'] is not None:
            playlists = playlists.filter(owner__username=options['owner'])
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
