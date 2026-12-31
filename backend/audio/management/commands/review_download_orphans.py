"""Review interrupted download attempts. Never sweep legacy or published directories."""

import stat
import time

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from audio.storage_service import (
    DOWNLOAD_PREFIX, OWNER_MEDIA_DIRECTORY, absolute_media_path, download_workspace_referenced, relative_media_path,
)
from common.scratch import discard_workspace, managed_workspaces
from download.models import DownloadQueue


def _inactive_size(path, cutoff):
    total = 0
    for child in path.iterdir():
        info = child.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mtime >= cutoff:
            return None
        total += info.st_size
    return total


class Command(BaseCommand):
    help = 'List abandoned download workspaces. Remove only one reviewed relative path with --remove.'

    def add_arguments(self, parser):
        parser.add_argument('--remove', metavar='PATH', help='Exact relative directory from a previous report')

    def handle(self, *args, **options):
        selected = options['remove']
        root = absolute_media_path(OWNER_MEDIA_DIRECTORY)
        cutoff = time.time() - max(86400, settings.DOWNLOAD_TASK_SOFT_LIMIT_SECONDS + 3600)
        count = 0
        if root.is_symlink():
            raise CommandError('Cannot review a linked media directory.')
        for owner in root.iterdir() if root.exists() else ():
            if not owner.name.isdecimal() or owner.is_symlink() or not owner.is_dir():
                continue
            for path in managed_workspaces(owner, DOWNLOAD_PREFIX, older_than=cutoff):
                name = relative_media_path(path)
                queue_id = path.name.removeprefix(DOWNLOAD_PREFIX).partition('-')[0]
                if not queue_id.isdecimal() or (selected is not None and selected != name):
                    continue
                with transaction.atomic():
                    # Wait out any publication before checking references across all owners.
                    job = DownloadQueue.objects.select_for_update().filter(pk=queue_id).first()
                    if (job and job.status == 'downloading') or download_workspace_referenced(path):
                        continue
                    try:
                        size = _inactive_size(path, cutoff)
                    except FileNotFoundError:
                        continue
                    if size is None:
                        continue
                    if selected is not None:
                        if not discard_workspace(owner, path, DOWNLOAD_PREFIX, older_than=cutoff):
                            raise CommandError('Workspace changed or cleanup failed. Review again.')
                        self.stdout.write(f'Removed {name} ({size} bytes)')
                        return
                    self.stdout.write(f'{name} ({size} bytes)')
                    count += 1
        if selected is not None:
            raise CommandError('No matching inactive, unreferenced download workspace. Review again.')
        self.stdout.write(f'Dry run. Found {count} candidate(s). No files removed.')
