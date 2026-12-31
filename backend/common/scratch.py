"""Private workspaces for exports, uploads and download attempts."""

import logging
import os
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path

from django.core.signing import BadSignature, Signer

logger = logging.getLogger(__name__)
EXPORT = '.soundwave-export-'
UPLOAD = '.soundwave-upload-'
_MARKER = '.soundwave-owner'
_SALT = 'soundwave.scratch.v1'


def _identity(path, info):
    # A copied marker, a renamed directory or an old unmarked workspace is ambiguous.
    return f'{path.name}:{info.st_ino}'


def create_workspace(root, prefix):
    path = Path(tempfile.mkdtemp(prefix=prefix, dir=root))
    marker_path = path / _MARKER
    try:
        with marker_path.open('xb') as marker:
            marker.write(Signer(salt=_SALT).sign(_identity(path, path.lstat())).encode('ascii'))
    except Exception:
        # Only undo our own allocation. Never recursively remove an unsigned directory.
        try:
            marker_path.unlink(missing_ok=True)
            path.rmdir()
        except OSError:
            logger.warning('Could not undo scratch allocation')
        raise
    return path


@contextmanager
def _directory(path, parent=None):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def _regular(info):
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def _owned(fd, path, older_than):
    info = os.fstat(fd)
    if info.st_uid != os.geteuid() or (older_than is not None and info.st_mtime >= older_than):
        return False
    if not _regular(os.stat(_MARKER, dir_fd=fd, follow_symlinks=False)):
        return False
    marker = os.open(_MARKER, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    try:
        if not _regular(os.fstat(marker)):
            return False
        signed = os.read(marker, 512)
        return len(signed) < 512 and Signer(salt=_SALT).unsign(signed.decode('ascii')) == _identity(path, info)
    except (BadSignature, UnicodeDecodeError):
        return False
    finally:
        os.close(marker)


def managed_workspaces(root, prefix, *, older_than=None):
    """Discovery only. Discard always repeats the ownership check."""
    for path in root.iterdir():
        if not path.name.startswith(prefix):
            continue
        try:
            with _directory(path) as fd:
                if _owned(fd, path, older_than):
                    yield path
        except FileNotFoundError:
            continue  # No marker, or already collected.
        except OSError as error:
            logger.warning('Skipping scratch entry %s: %s', path, error)


def _clear_contents(fd, prefix, keep_file):
    # There is only one nested layout: a playlist ZIP's temporary tracks folder.
    # Never recurse into arbitrary directories. Keep the marker for failed retries.
    files = set(os.listdir(fd)) - {_MARKER}
    tracks = prefix == EXPORT and 'tracks' in files
    if tracks:
        files.remove('tracks')
    if not all(_regular(os.stat(name, dir_fd=fd, follow_symlinks=False)) for name in files):
        return False
    if keep_file is not None:
        if keep_file not in files:
            return False
        files.remove(keep_file)
    if tracks:
        with _directory('tracks', fd) as nested:
            if os.fstat(nested).st_dev != os.fstat(fd).st_dev:
                return False
            names = os.listdir(nested)
            if not all(_regular(os.stat(name, dir_fd=nested, follow_symlinks=False)) for name in names):
                return False
            for name in names:
                os.unlink(name, dir_fd=nested)
        os.rmdir('tracks', dir_fd=fd)
    for name in files:
        os.unlink(name, dir_fd=fd)
    return True


def discard_workspace(root, path, prefix, *, older_than=None, keep_file=None):
    """Clear a verified child, optionally leaving a published download in place."""
    if path.parent != root or path.name == '..':
        return False
    try:
        with _directory(root) as parent:
            try:
                os.stat(path.name, dir_fd=parent, follow_symlinks=False)
            except FileNotFoundError:
                return True  # Includes legacy directories removed by the operator.
            if not path.name.startswith(prefix):
                return False
            with _directory(path.name, parent) as fd:
                if os.fstat(fd).st_dev != os.fstat(parent).st_dev:
                    return False
                if not _owned(fd, path, older_than) or not _clear_contents(fd, prefix, keep_file):
                    return False
                if not os.path.samestat(os.fstat(fd), os.stat(path.name, dir_fd=parent, follow_symlinks=False)):
                    return False
                os.unlink(_MARKER, dir_fd=fd)
                if keep_file is None:
                    os.rmdir(path.name, dir_fd=parent)
                return True
    except OSError as error:
        logger.warning('Could not discard scratch entry %s: %s', path, error)
        return False


def prepare_upload_spool(root):
    """Called once before workers start on the single-replica installation."""
    for previous in managed_workspaces(root, UPLOAD):
        discard_workspace(root, previous, UPLOAD)
    return create_workspace(root, UPLOAD)


if __name__ == '__main__':
    # Settings validate both roots before any cleanup, even on a direct container run.
    from config.settings import FILE_UPLOAD_TEMP_DIR

    print(prepare_upload_spool(Path(FILE_UPLOAD_TEMP_DIR)))
