"""Account changes shared by the management API and the optional Django admin."""

import logging
from contextlib import contextmanager
from pathlib import Path

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, transaction
from django.db.models import Q
from django.http import Http404

from audio.models import Audio
from audio.models_local import LocalAudio, LocalAudioPlaylist
from audio.storage_service import absolute_media_path, remove_if_unreferenced
from user.models import Account, Passkey
from user.views import AVATAR_DIR, custom_avatar_file

logger = logging.getLogger(__name__)
ACTIVE_MANAGER = Q(is_active=True) & (Q(is_admin=True) | Q(is_superuser=True))


class AccountChangeRefused(PermissionDenied):
    """The requested change would remove the operator or the last active manager."""


@contextmanager
def account_changes(account_ids, *, deleting=False):
    """Serialize lifecycle writes, including mixed bulk selections, in one lock order."""
    ids = set(account_ids)
    with transaction.atomic():
        rows = Account.objects.select_for_update().filter(ACTIVE_MANAGER | Q(pk__in=ids)).order_by('pk')
        targets = {row.pk: row for row in rows if row.pk in ids}
        if targets.keys() != ids:
            raise Http404('Account no longer exists')
        yield targets
        # Test the entire proposed change before committing it or running file callbacks.
        if not Account.objects.filter(ACTIVE_MANAGER).exists():
            if deleting:
                raise AccountChangeRefused('Cannot delete the last admin user')
            raise AccountChangeRefused('Cannot demote or deactivate the last active admin')


def set_active(account_ids, active):
    with account_changes(account_ids) as accounts:
        return Account.objects.filter(pk__in=accounts).update(is_active=active)


def reset_factors(account_ids):
    """A passkey also satisfies both factors. Remove all three methods atomically."""
    with account_changes(account_ids) as accounts:
        count = Account.objects.filter(pk__in=accounts).update(
            two_factor_enabled=False, two_factor_secret='', backup_codes=[],
        )
        Passkey.objects.filter(user_id__in=accounts).delete()
        return count


_UPLOAD_FIELDS = (
    (LocalAudio, 'file'),
    (LocalAudio, 'cover_art'),
    (LocalAudioPlaylist, 'cover_image'),
)


def remove_unreferenced_media(paths):
    """Run after commit. A remaining reference, including a legacy upload, keeps the bytes."""
    errors = []
    removed = 0
    directories = set()
    try:
        for model, field in _UPLOAD_FIELDS:
            references = model.objects.filter(**{f'{field}__in': paths}).values_list(field, flat=True)
            paths.difference_update(references)
    except DatabaseError:
        logger.exception('Could not check remaining upload references after deletion')
        errors.append('Could not verify remaining media references.')
        paths.clear()

    for name in paths:
        try:
            if remove_if_unreferenced(name):
                removed += 1
                parent = absolute_media_path(name).parent
                if parent != Path(settings.MEDIA_ROOT):
                    directories.add(parent)
        except (OSError, DatabaseError, ValueError) as error:
            logger.warning('Media cleanup failed for %s (%s)', name, type(error).__name__)
            errors.append('Could not remove a media file.')

    for directory in directories:
        try:
            directory.rmdir()
        except OSError:
            pass  # Other owners may still have files here.

    return removed, errors


def _remove_files(paths, avatars, result):
    result['files_deleted'], errors = remove_unreferenced_media(paths)
    for path in avatars:
        try:
            if not Account.objects.filter(Q(avatar=path.name) | Q(avatar__endswith='/' + path.name)).exists():
                path.unlink(missing_ok=True)
        except (OSError, DatabaseError, ValueError) as error:
            logger.warning('Account avatar cleanup failed for %s (%s)', path.name, type(error).__name__)
            errors.append('Could not remove an avatar.')

    result['outcome'] = 'cleanup_incomplete' if errors else 'deleted'
    if errors:
        result['file_errors'] = errors
        result['message'] = 'Account deletion committed. File cleanup is incomplete.'
    else:
        result['message'] = 'Account deletion complete.'


def delete_accounts(account_ids, actor):
    """Delete all selected rows together. Counts are final once the outer transaction commits."""
    with account_changes(account_ids, deleting=True) as accounts:
        if actor.pk in accounts:
            raise AccountChangeRefused('Cannot delete your own account')

        # Cascades skip model delete methods. Capture the names while the owners still exist.
        paths = set(Audio.objects.filter(owner_id__in=accounts).values_list('file_path', flat=True))
        for model, field in _UPLOAD_FIELDS:
            paths.update(model.objects.filter(owner_id__in=accounts).values_list(field, flat=True))
        paths.discard(None)
        paths.discard('')
        avatars = {custom_avatar_file(user.avatar, AVATAR_DIR) for user in accounts.values()}
        avatars.discard(None)
        for account in accounts.values():
            account.delete()

        result = {'message': 'Account deletion pending commit.', 'files_deleted': 0}

        def cleanup():
            _remove_files(paths, avatars, result)
            logger.info('Accounts %s deleted by %s. %d media files removed.', list(accounts), actor.pk,
                        result['files_deleted'])

        transaction.on_commit(cleanup)
    return result
