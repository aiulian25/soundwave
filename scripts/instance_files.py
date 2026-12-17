"""Run with the SoundWave image's Python, as the owner of the two bind mounts."""

import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tarfile
from contextlib import ExitStack


MOUNTS = {name: Path('/app') / name for name in ('audio', 'data')}


def require_empty(token=None):
    for root in MOUNTS.values():
        if (root.is_symlink() or not root.is_dir()
                or any(p.name != token for p in root.iterdir())
                or (token and not (root / token / 'files').is_dir())):
            raise ValueError(f'{root} must be an empty directory. Move existing contents aside first.')


def regular_files(directory, skip=None):
    # Unlike a find | sort | xargs pipeline, a failed directory read is fatal.
    for path in directory.iterdir():
        if path == skip:
            continue
        mode = path.lstat().st_mode
        if stat.S_ISDIR(mode):
            yield from regular_files(path)
        elif stat.S_ISREG(mode):
            yield path
        else:
            raise ValueError('Only regular files and directories can be backed up.')


def inventory(roots, stages=None):
    """Match the original byte-sorted GNU sha256sum format, including escaped names."""
    for name, root in roots.items():
        if root.is_symlink() or not root.is_dir():
            raise ValueError(f'Missing {name} directory.')
        skip = stages[name] if stages else None
        for path in sorted(regular_files(root, skip), key=os.fsencode):
            relative = os.fsencode(Path(name) / path.relative_to(root))
            escaped = relative.replace(b'\\', b'\\\\').replace(b'\n', b'\\n').replace(b'\r', b'\\r')
            with path.open('rb') as source:
                digest = hashlib.file_digest(source, 'sha256').hexdigest().encode()
            yield (b'\\' if relative != escaped else b'') + digest + b'  ' + escaped + b'\n'


def extract(roots):
    """Stream only the two trees to private storage on their own filesystems."""
    seen = set()
    with tarfile.open(fileobj=sys.stdin.buffer, mode='r|') as archive:
        for member in archive:
            path = Path(member.name)
            if (not path.parts or path.parts[0] not in roots or '..' in path.parts
                    or str(path) != member.name or path in seen):
                raise ValueError('Invalid or repeated archive path.')
            seen.add(path)
            target = roots[path.parts[0]].joinpath(*path.parts[1:])
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile() and len(path.parts) > 1:
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(member) as source, target.open('xb') as dest:
                    shutil.copyfileobj(source, dest, length=1024 * 1024)
                target.chmod(member.mode & 0o777)
                os.utime(target, (member.mtime, member.mtime))
            else:
                raise ValueError('Only regular files and directories are allowed in the archive.')
    if not all(Path(name) in seen for name in roots):
        raise ValueError('Archive must include both audio and data directory entries.')


def stage(stages):
    require_empty()
    with ExitStack() as cleanup:
        for directory in stages.values():
            directory.mkdir(mode=0o700)
            cleanup.callback(shutil.rmtree, directory)
        roots = {key: directory / 'files' for key, directory in stages.items()}
        extract(roots)
        sys.stdout.buffer.writelines(inventory(roots))
        sys.stdout.buffer.flush()
        cleanup.pop_all()


def move_exclusive(source, target):
    # The runtime is Linux. A separate exists() test followed by rename() could
    # overwrite a file created in between. Both paths are on the same mount.
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    at_fdcwd, no_replace = -100, 1
    if rename(at_fdcwd, os.fsencode(source), at_fdcwd, os.fsencode(target), no_replace):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def identity(path):
    # Include descendants so rollback never deletes a new file in a moved directory.
    info = path.lstat()
    if stat.S_ISDIR(info.st_mode):
        return [info.st_ino, {p.name: identity(p) for p in path.iterdir()}]
    return info.st_ino


def promote(stages, token):
    require_empty(token)
    for directory in stages.values():
        # Record identities before moving anything so a failed database switch
        # can withdraw just this run's entries, including a partial move.
        entries = {p.name: identity(p) for p in (directory / 'files').iterdir()}
        journal = directory / 'moves.tmp'
        journal.write_text(json.dumps(entries))
        journal.rename(directory / 'moves.json')
        for name in entries:
            move_exclusive(directory / 'files' / name, directory.parent / name)

    # Re-read the promoted files before switching the database. Exclude only
    # this run's private staging directories.
    for line in inventory(MOUNTS, stages):
        if sys.stdin.buffer.readline() != line:
            raise ValueError('Restored file verification failed.')
    if sys.stdin.buffer.read(1):
        raise ValueError('A restored file is missing.')


def rollback(stages):
    for directory in stages.values():
        journal = directory / 'moves.json'
        if journal.exists():
            for name, original in json.loads(journal.read_text()).items():
                staged = directory / 'files' / name
                if not staged.exists():
                    published = directory.parent / name
                    if identity(published) != original:
                        raise ValueError('Destination changed during promotion. Inspect staging before retrying.')
                    move_exclusive(published, staged)
        shutil.rmtree(directory)


def main(action, token=None):
    os.umask(0o077)
    if action == 'manifest':
        sys.stdout.buffer.writelines(inventory(MOUNTS))
        return
    if not token or not re.fullmatch(r'sw_restore_[a-zA-Z0-9]{12}', token):
        raise ValueError('Invalid staging name.')
    stages = {key: root / ('.' + token) for key, root in MOUNTS.items()}
    if action == 'check':
        require_empty('.' + token)
    elif action == 'stage':
        stage(stages)
    elif action == 'promote':
        promote(stages, '.' + token)
    elif action == 'rollback':
        rollback(stages)
    elif action == 'finish':
        for directory in stages.values():
            (directory / 'moves.json').unlink()
            (directory / 'files').rmdir()
            directory.rmdir()
    else:
        raise ValueError('Unknown file operation.')


if __name__ == '__main__':
    try:
        main(*sys.argv[1:])
    except (OSError, tarfile.TarError, ValueError) as exc:
        sys.exit(f'Instance files: {exc}')
