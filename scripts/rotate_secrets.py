"""Rotate service passwords, keeping both configurations until the stack is ready."""

import argparse
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import time


ENV = Path('.env')
PENDING = Path('.env.rotation')
PG = 'POSTGRES_PASSWORD'
REDIS = 'REDIS_PASSWORD'


def refuse(message, status=1):
    print(f'ERROR: {message}', file=sys.stderr)
    raise SystemExit(status)


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_private(path, data):
    # Request 0600 explicitly even when the parent directory has a default ACL.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as output:
        output.write(data)
        output.flush()
        os.fsync(output.fileno())
    if path.read_bytes() != data:
        refuse('Could not verify staged settings.')


def require_private(path, directory=False):
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        refuse('Recovery state must be private, locally owned and free of symlinks.')


def passwords(data):
    # Only rewrite the two literal, single-line assignments used by both installers.
    result = {}
    for key in (PG, REDIS):
        entries = re.findall(rb'(?m)^[ \t]*(?:export[ \t]+)?' + key.encode() + rb'\b[^\r\n]*', data)
        if len(entries) != 1 or not re.fullmatch(key.encode() + rb'=[^\x00\r\n]+', entries[0]):
            refuse(f'Expected exactly one plain, nonempty {key} assignment in .env.')
        result[key] = entries[0].split(b'=', 1)[1].decode()
    return result


def replace_passwords(data, values):
    for key, value in values.items():
        data = re.sub(rb'(?m)^' + key.encode() + rb'=[^\r\n]*', f'{key}={value}'.encode(), data)
    return data


def compose(command, *args, stdin=b'', env=None, timeout=30):
    # Do not forward Compose or database diagnostics. Even an error can contain a secret.
    return subprocess.run([*command, *args], input=stdin, env=env, timeout=timeout,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)


def target(command, path, values):
    result = compose(command, '--env-file', str(path), 'config', '--format', 'json')
    if result.returncode:
        refuse('Compose rejected the configuration.')
    config = json.loads(result.stdout)
    services = config['services']
    app = services['soundwave']['environment']
    pg = services['soundwave-pg']['environment']
    redis = services['soundwave-redis']['environment']
    if (pg.get(PG) != values[PG] or redis.get(REDIS) != values[REDIS]
            or any(app.get(key) != value for key, value in values.items())
            or app.get('DATABASE_URL') or app.get('POSTGRES_HOST') != 'soundwave-pg'
            or app.get('REDIS_HOST') != 'soundwave-redis'
            or any(app.get(key) != pg[key] for key in ('POSTGRES_USER', 'POSTGRES_DB'))):
        refuse('Compose must use the .env credentials for the same PostgreSQL and Redis services.')
    return {'file': str(Path(command[-1]).resolve()), 'project': config['name'],
            'role': pg['POSTGRES_USER'], 'database': pg['POSTGRES_DB']}


def postgres(command, target_info, password, replacement=None):
    # Use the service address. Localhost can allow trust authentication inside the image.
    # psql's password prompt takes the new value twice on stdin and encrypts it client-side.
    query = r'\password' if replacement else 'SELECT 1'
    return compose(command, 'exec', '-T', '-e', 'PGPASSWORD', 'soundwave-pg',
                   'psql', '-X', '-w', '-At', '-v', 'ON_ERROR_STOP=1', '-h', 'soundwave-pg',
                   '-U', target_info['role'], '-d', target_info['database'], '-c', query,
                   env=dict(os.environ, PGPASSWORD=password),
                   stdin=(replacement + '\n').encode() * 2 if replacement else b'')


def accepts(command, target_info, password):
    result = postgres(command, target_info, password)
    if result.returncode == 2:  # psql connection failure. Never act without a positive match too.
        return False
    if result.returncode or result.stdout.strip() != b'1':
        refuse('Could not check Postgres authentication.', result.returncode or 1)
    return True


def verify(command, target_info, old, new):
    result = compose(command, 'up', '-d', '--no-build', '--pull', 'never',
                     '--wait', '--wait-timeout', '180', timeout=300)
    if result.returncode:
        refuse('Could not recreate containers after updating .env.', result.returncode)
    if not accepts(command, target_info, new[PG]) or accepts(command, target_info, old[PG]):
        refuse('Postgres verification failed after restart.')
    # redis-cli can exit successfully with an error reply or PONG on a server without auth.
    for password, expected in ((new[REDIS], b'PONG'), (old[REDIS], b'NOAUTH')):
        ping = compose(command, 'exec', '-T', '-e', 'REDISCLI_AUTH', 'soundwave-redis',
                       'redis-cli', '--raw', 'ping', env=dict(os.environ, REDISCLI_AUTH=password))
        if ping.returncode or ping.stdout.split()[:1] != [expected]:
            refuse('Redis verification failed.', ping.returncode or 1)
    # A new scheduler may need a full heartbeat interval before readiness passes.
    deadline = time.monotonic() + 100
    while True:
        check = compose(command, 'exec', '-T', 'soundwave', 'python', 'manage.py', 'readiness')
        if check.returncode == 0:
            return
        if check.returncode != 1 or time.monotonic() >= deadline:
            refuse('SoundWave readiness verification failed.', check.returncode)
        time.sleep(5)


def rotate(command, resume, work):
    if PENDING.is_symlink() or PENDING.exists() != resume:
        refuse('Use --resume only with an existing, intact .env.rotation directory.')
    info = ENV.lstat()
    if not stat.S_ISREG(info.st_mode) or not info.st_mode & 0o222 or not os.access(ENV, os.W_OK):
        refuse('Expected a writable regular .env file.')
    current = ENV.read_bytes()
    stage = work / 'pending'
    if resume:
        require_private(PENDING, directory=True)
        require_private(PENDING / 'target.json')
        require_private(PENDING / 'next.env')
        record = json.loads((PENDING / 'target.json').read_bytes())
        if not re.fullmatch(r'\.env\.bak\.\d+', record['backup']):
            refuse('Invalid backup reference.')
        backup = Path(record['backup'])
        require_private(backup)
        original = backup.read_bytes()
        candidate = (PENDING / 'next.env').read_bytes()
        new = passwords(candidate)
        if current not in (original, candidate) or candidate != replace_passwords(original, new):
            refuse('Settings have changed outside rotation. Preserve all copies and reconcile first.')
    else:
        backup = Path(datetime.now(timezone.utc).strftime('.env.bak.%Y%m%d%H%M%S%f'))
        original = current
        new = {PG: secrets.token_hex(24), REDIS: secrets.token_hex(24)}
        candidate = replace_passwords(original, new)

    old = passwords(original)
    if (passwords(candidate) != new or any(not re.fullmatch('[0-9a-f]{48}', v) for v in new.values())
            or new[PG] == new[REDIS] or set(old.values()) & set(new.values())):
        refuse('Invalid replacement credentials.')
    install = work / 'install.env'
    write_private(install, candidate)
    destination = target(command, backup if resume else ENV, old)
    if destination != target(command, install, new) or (resume and record['target'] != destination):
        refuse('Compose target changed. Use the original project, file, role and database.')
    command = [*command, '--env-file', str(ENV)]
    running = compose(command, 'ps', '--status', 'running', '-q', 'soundwave-pg')
    if running.returncode or len(running.stdout.split()) != 1:
        refuse('soundwave-pg not running or not uniquely identified.')

    old_works = accepts(command, destination, old[PG])
    new_works = accepts(command, destination, new[PG])
    if old_works == new_works or (not resume and not old_works):
        refuse('Cannot identify a unique working Postgres password. Check the database and its authentication settings.')

    if not resume:
        # Publish the complete recovery record before sending anything that could commit.
        stage.mkdir(mode=0o700)
        write_private(stage / 'next.env', candidate)
        write_private(stage / 'target.json', json.dumps({'backup': backup.name, 'target': destination}).encode())
        sync_directory(stage)
        write_private(backup, original)
        stage.rename(PENDING)
        sync_directory('.')

    if ENV.read_bytes() != current:
        refuse('.env changed during preparation.')
    if old_works:
        print('==> Rotating Postgres password', flush=True)
        change = postgres(command, destination, old[PG], new[PG])
        if change.returncode:
            refuse('Postgres password change outcome uncertain.', change.returncode)
        if not accepts(command, destination, new[PG]) or accepts(command, destination, old[PG]):
            refuse('Could not confirm the Postgres password change.')

    if ENV.read_bytes() != current:
        refuse('.env changed during rotation.')
    install.replace(ENV)
    sync_directory('.')
    print('==> Recreating and verifying services', flush=True)
    verify(command, destination, old, new)
    if ENV.read_bytes() != candidate:
        refuse('.env changed during verification.')
    PENDING.rename(stage)
    sync_directory('.')
    print(f'Done. Services verified. Keep {backup} private until no longer needed.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('-f', default='docker-compose.prod.yml', metavar='COMPOSE_FILE')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--yes', '-y', action='store_true')
    parser.add_argument('--resume', action='store_true', help='finish the saved rotation without generating new passwords')
    args = parser.parse_args()
    if not ENV.is_file() or not Path(args.f).is_file():
        refuse('Missing .env or Compose file.')
    if args.dry_run:
        print('DRY-RUN> Stage private .env recovery files, rotate Postgres and Redis, then verify services.')
        return
    if not args.yes and input('Update .env and rotate Postgres and Redis on this stack? [y/N] ') not in ('y', 'Y'):
        print('Aborted.')
        return
    os.umask(0o077)
    # A directory lock survives atomic replacement of .env and releases on process death.
    lock = os.open('.', os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with tempfile.TemporaryDirectory(prefix='.env.rotation-', dir='.') as folder:
            rotate(['docker', 'compose', '-f', args.f], args.resume, Path(folder))
    finally:
        os.close(lock)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired, KeyboardInterrupt, EOFError):
        refuse('Rotation interrupted. Check the configuration, exclusive access, file permissions and service availability.')
    finally:
        if PENDING.exists():
            print('Keep .env.rotation and its .env.bak.* file private. Do not restore .env alone. '
                  'Use the same Compose project and file with --resume. See docs/BACKUP_RESTORE.md.', file=sys.stderr)
