"""Correct stored track sizes from the files on disk, which quota accounting now relies on.

Older downloads stored the size upstream metadata reported, often 0, and older artwork downloads
stored none. Dry run by default; never touches files, and a missing file leaves its row alone.
"""

from django.core.management.base import BaseCommand

from audio.models import Audio
from audio.models_artwork import Artwork
from audio.storage_service import contained_media_path

BYTES_PER_MEGABYTE = 1024 * 1024


class Command(BaseCommand):
    help = 'Set stored sizes of tracks, or of artwork, from the files on disk. Dry run unless --apply.'

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help='Update the rows')
        parser.add_argument('--artwork', action='store_true', help='Check kept artwork images instead of tracks')
        parser.add_argument('--limit', type=int, default=None, help='Check at most this many rows')
        parser.add_argument(
            '--start-after', type=int, metavar='PK',
            help='Resume after this primary key (last_pk from the previous batch)',
        )

    def handle(self, *args, **options):
        model, path_field = (Artwork, 'local_path') if options['artwork'] else (Audio, 'file_path')
        rows = model.objects.exclude(**{path_field: ''}).order_by('pk')
        if options['start_after'] is not None:
            rows = rows.filter(pk__gt=options['start_after'])
        if options['limit'] is not None:
            rows = rows[:options['limit']]

        changed = 0
        missing = 0
        difference_bytes = 0
        last_pk = None
        for row in rows.iterator():
            last_pk = row.pk
            path = contained_media_path(getattr(row, path_field))
            if path is None or not path.is_file():
                missing += 1
                continue
            actual_bytes = path.stat().st_size
            if actual_bytes == row.file_size:
                continue
            changed += 1
            difference_bytes += actual_bytes - (row.file_size or 0)
            if options['apply']:
                model.objects.filter(pk=row.pk).update(file_size=actual_bytes)

        verb = 'Updated' if options['apply'] else 'Would update'
        self.stdout.write(
            f'{verb} {changed} row(s), a difference of {difference_bytes // BYTES_PER_MEGABYTE} MB; '
            f'{missing} file(s) missing on disk.'
        )
        self.stdout.write(f'last_pk={last_pk if last_pk is not None else "none"}')
