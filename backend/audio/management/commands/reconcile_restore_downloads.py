"""Recover missing download queue rows from interrupted library restores."""

from django.core.management.base import BaseCommand

from appsettings.backup import reconcile_restore_downloads
from audio.models import Audio


class Command(BaseCommand):
    help = 'Find fileless tracks without a download job. Dry run unless --apply.'

    def add_arguments(self, parser):
        parser.add_argument('--owner', help='Limit recovery to this username.')
        parser.add_argument('--apply', action='store_true', help='Queue missing downloads for the pending sweep.')

    def handle(self, *args, **options):
        tracks = Audio.objects.filter(file_path='')
        if options['owner'] is not None:
            tracks = tracks.filter(owner__username=options['owner'])
        owners = tracks.order_by('owner_id').values_list('owner_id', flat=True).distinct()
        count = deferred = 0
        for pk in owners:
            admitted, waiting = reconcile_restore_downloads(pk, apply=options['apply'], include_deferred=True)
            count += admitted
            deferred += waiting
        action = 'Queued' if options['apply'] else 'Would queue'
        self.stdout.write(f'{action} {count} missing restore download(s).')
        if deferred:
            self.stdout.write(f'{deferred} deferred by queue limits. Run again after space becomes available.')
