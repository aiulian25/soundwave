"""Remove kept artwork images that no track, playlist or channel points at any more.

Images of items deleted before deletions cleaned up after themselves were left on disk. Dry run by default; only files
directly inside the artwork folder are considered, and in-progress downloads are skipped.
"""

from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction

from audio.artwork_images import ARTWORK_SUBDIRECTORY, delete_artwork_file
from audio.models_artwork import Artwork, lock_artwork_publication

BYTES_PER_MEGABYTE = 1024 * 1024
PARTIAL_DOWNLOAD_PREFIX = '.'


class Command(BaseCommand):
    help = 'Delete artwork files nothing references. Dry run unless --apply.'

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help='Delete the files')

    def handle(self, *args, **options):
        artwork_folder = Path(settings.MEDIA_ROOT) / ARTWORK_SUBDIRECTORY
        if not artwork_folder.is_dir():
            self.stdout.write('No artwork folder; nothing to do.')
            return

        # The snapshot only avoids work. A worker can commit a reference at any time.
        referenced = set(Artwork.objects.exclude(local_path='').values_list('local_path', flat=True))
        count = orphan_bytes = 0
        for image in artwork_folder.iterdir():
            local_path = str(image.relative_to(settings.MEDIA_ROOT))
            if local_path in referenced or image.name.startswith(PARTIAL_DOWNLOAD_PREFIX) or not image.is_file():
                continue
            with transaction.atomic():
                if options['apply']:
                    lock_artwork_publication()
                if image.is_symlink() or Artwork.objects.filter(local_path=local_path).exists():
                    continue
                try:
                    size = image.stat().st_size
                except FileNotFoundError:
                    continue
                if options['apply'] and not delete_artwork_file(local_path):
                    continue
                count += 1
                orphan_bytes += size

        verb = 'Removed' if options['apply'] else 'Would remove'
        megabytes = orphan_bytes / BYTES_PER_MEGABYTE
        self.stdout.write(f'{verb} {count} file(s), {megabytes:.1f} MB ({orphan_bytes} bytes), that nothing references.')
