"""Correct stored track sizes from the files on disk, which quota accounting now relies on.

Older downloads stored the size upstream metadata reported, often 0, and older artwork downloads
stored none. Dry run by default; never touches files, and a missing file leaves its row alone.
"""

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Sum

from audio.models import Audio
from audio.models_artwork import Artwork
from audio.models_local import LocalAudio, LocalAudioPlaylist
from audio.storage_service import contained_media_path, lock_storage_owner
from common.media_files import available_media_path

BYTES_PER_MEGABYTE = 1024 * 1024


class Command(BaseCommand):
    help = 'Set stored sizes of tracks, artwork or uploaded covers, from the files on disk. Dry run unless --apply.'

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help='Update the rows')
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument('--local-covers', choices=('tracks', 'playlists'), help='Check uploaded covers')
        mode.add_argument('--artwork', action='store_true', help='Check kept artwork images instead of tracks')
        parser.add_argument('--limit', type=int, default=None, help='Check at most this many rows')
        parser.add_argument(
            '--start-after', type=int, metavar='PK',
            help='Resume after this primary key (last_pk from the previous batch)',
        )

    def handle(self, *args, **options):
        if options['local_covers']:
            return self.check_covers(options)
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

    def check_covers(self, options):
        model, field = (LocalAudio, 'cover_art') if options['local_covers'] == 'tracks' else (
            LocalAudioPlaylist, 'cover_image',
        )
        size = field + '_size'
        rows = model.objects.exclude(**{field: ''}).exclude(**{field: None}).order_by('pk')
        if options['start_after'] is not None:
            rows = rows.filter(pk__gt=options['start_after'])
        if options['limit'] is not None:
            rows = rows[:options['limit']]

        changed = missing = skipped = delta = 0
        last_pk = None
        for pk, owner, name, previous in rows.values_list('pk', 'owner_id', field, size).iterator():
            last_pk = pk
            path = available_media_path(name)
            try:
                actual = path.stat().st_size if path else None
            except OSError:
                actual = None
            if actual is None:
                missing += 1
                continue
            if previous == actual:
                continue
            if options['apply']:
                with transaction.atomic():
                    # Match the upload lock order. Never charge an old measurement to a new cover.
                    account = lock_storage_owner(owner)
                    observed = model.objects.filter(pk=pk, owner_id=owner, **{field: name, size: previous})
                    if account is None or not observed.update(**{size: actual}):
                        skipped += 1
                        continue
            changed += 1
            delta += actual - previous

        verb = 'Updated' if options['apply'] else 'Would update'
        self.stdout.write(f'{verb} {changed} row(s), delta_bytes={delta}, missing={missing}, changed_during_scan={skipped}')
        if options['apply']:
            tracks = LocalAudio.objects.aggregate(files=Sum('file_size'), covers=Sum('cover_art_size'))
            playlists = LocalAudioPlaylist.objects.aggregate(covers=Sum('cover_image_size'))
            total = (tracks['files'] or 0) + (tracks['covers'] or 0) + (playlists['covers'] or 0)
            self.stdout.write(f'local_stored_bytes={total}')
        self.stdout.write(f'last_pk={last_pk if last_pk is not None else "none"}')
