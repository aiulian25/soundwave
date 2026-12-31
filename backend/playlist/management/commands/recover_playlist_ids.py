"""Preview or repair legacy custom IDs without changing provider identities."""
import json

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from download.models import DownloadQueue
from playlist.identifiers import routable_playlist_id
from playlist.models import Playlist
from user.models import Account, UserConfig, extra_settings_fit

ORDER = 'soundwave-playlist-order'


class Command(BaseCommand):
    help = 'Print the owner-scoped playlist ID map. Only --apply-custom writes changes.'

    def add_arguments(self, parser):
        parser.add_argument('--owner', type=int, required=True)
        parser.add_argument('--apply-custom', action='store_true')

    @transaction.atomic
    def handle(self, *, owner, apply_custom, **options):
        if not Account.objects.select_for_update().filter(pk=owner).exists():
            raise CommandError('Unknown owner')
        rows = list(Playlist.objects.select_for_update().filter(owner_id=owner).order_by('pk'))
        taken = {row.playlist_id for row in rows}
        mapping = {}
        report = []
        for row in rows:
            old = row.playlist_id
            if routable_playlist_id(old):
                continue
            new = None
            if not row.syncs_with_youtube:
                new = f'custom-recovered-{row.pk}'
                suffix = 1
                while new in taken:
                    suffix += 1
                    new = f'custom-recovered-{row.pk}-{suffix}'
                taken.add(new)
                mapping[old] = new
                if apply_custom:
                    row.playlist_id = new
                    row.save(update_fields=['playlist_id'])
                    if old:  # Blank is also the sentinel for unrelated manual downloads.
                        DownloadQueue.objects.filter(owner_id=owner, source_playlist_id=old).update(source_playlist_id=new)
            report.append({'owner': owner, 'pk': row.pk, 'old': old, 'new': new})
        if apply_custom and mapping:
            config = UserConfig.objects.select_for_update().filter(user_id=owner).first()
            order = config.extra_settings.get(ORDER) if config else None
            if isinstance(order, list):
                config.extra_settings[ORDER] = [mapping.get(k, k) if isinstance(k, str) else k for k in order]
                if not extra_settings_fit(config.extra_settings):
                    raise CommandError('Updated playlist order exceeds the settings limit. Reset the order first.')
                config.save(update_fields=['extra_settings'])
        return json.dumps(report)
