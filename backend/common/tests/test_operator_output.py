"""SW-001 and FIX-014. Exercise the rotation CLI without access to Docker.

Run from the checkout with python3 -m unittest discover -s backend/common/tests -p test_operator_output.py
"""

import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
OLD = 'fixture-current-value'


# The fake service keeps a password independently of .env, including when the
# client loses its reply. Do not put arguments or credentials in the call log.
def fake_docker():
    args = sys.argv[1:]
    assert args[:3] == ['compose', '-f', os.environ['EXPECTED_FILE']]
    args = args[3:]
    assert args[0] == '--env-file'
    if 'config' not in args:
        assert args[1] == '.env'
    fail = os.environ['FAIL_AT']
    env = Path('.env')
    pending = Path('.env.rotation')
    database = Path('database')

    def values(file):
        return dict(line.split('=', 1) for line in file.read_text().splitlines() if line and not line.startswith('#'))

    def step(name):
        with Path('calls').open('a') as out:
            print(name, file=out)
        if fail == name:
            print(env.read_text())
            if pending.exists():
                print((pending / 'next.env').read_text(), file=sys.stderr)
            sys.exit(23)

    assert not any(marker in str(args) for marker in ('fixture-current-value', 'fixture-cache'))
    assert not re.search('[a-f0-9]{48}', str(args))
    if 'config' in args:
        step('config')
        data = values(Path(args[args.index('--env-file') + 1]))
        pg = dict(POSTGRES_USER='owner', POSTGRES_DB='library',
                  POSTGRES_PASSWORD=os.environ.get('POSTGRES_PASSWORD', data['POSTGRES_PASSWORD']))
        redis = dict(REDIS_PASSWORD=data['REDIS_PASSWORD'])
        print(json.dumps({'name': 'test', 'services': {
            'soundwave-pg': {'environment': pg},
            'soundwave-redis': {'environment': redis},
            'soundwave': {'environment': dict(pg, **redis, POSTGRES_HOST='soundwave-pg', REDIS_HOST='soundwave-redis')},
        }}))
    elif 'ps' in args:
        step('ps')
        if fail != 'empty':
            assert '--status' in args and 'running' in args and '-q' in args
            print('123456789abc')
    elif 'psql' in args:
        assert 'PGPASSWORD' in args and args[args.index('-h') + 1] == 'soundwave-pg'
        assert args[args.index('-U') + 1] == 'owner' and args[args.index('-d') + 1] == 'library'
        password = os.environ['PGPASSWORD']
        if args[-1] == 'SELECT 1':
            step('probe')
            if fail == 'unavailable' or (password != database.read_text() and fail != 'trust'):
                sys.exit(2)
            print(1)
        else:
            assert args[-1] == r'\password' and password == database.read_text()
            backup, = Path('.').glob('.env.bak.*')
            assert backup.read_bytes() == env.read_bytes()
            assert pending.stat().st_mode & 0o777 == 0o700
            for path in (backup, pending / 'next.env', pending / 'target.json'):
                assert path.stat().st_mode & 0o777 == 0o600
            new = values(pending / 'next.env')['POSTGRES_PASSWORD']
            assert sys.stdin.read().splitlines() == [new, new]
            step('change')
            if fail != 'no_effect':
                database.write_text(new)
            step('lost_reply')
    elif 'up' in args:
        assert '--wait' in args and env.read_bytes() == (pending / 'next.env').read_bytes()
        assert values(env)['POSTGRES_PASSWORD'] == database.read_text()
        step('up')
    elif 'redis-cli' in args:
        assert 'REDISCLI_AUTH' in args
        password = os.environ['REDISCLI_AUTH']
        assert password in ('fixture-cache', values(env)['REDIS_PASSWORD'])
        step('redis')
        denied = fail == 'noauth' or (password == 'fixture-cache' and fail != 'open_cache')
        print('NOAUTH Authentication required.' if denied else 'PONG')
    elif args[-2:] == ['manage.py', 'readiness']:
        assert (pending / 'next.env').read_bytes() == env.read_bytes()
        step('readiness')
    else:
        sys.exit(20)


class RotationOutputTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / 'scripts').mkdir()
        for script in ('rotate-secrets.sh', 'rotate_secrets.py'):
            shutil.copy(ROOT / 'scripts' / script, self.root / 'scripts')
        (self.root / 'docker-compose.prod.yml').touch()
        self.env_file = self.root / '.env'
        self.original = f'POSTGRES_PASSWORD={OLD}\nREDIS_PASSWORD=fixture-cache\n'
        self.env_file.write_text(self.original)
        self.pending = self.root / '.env.rotation'
        self.database = self.root / 'database'
        self.database.write_text(OLD)
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        for name in ('bash', 'dirname'):
            (self.bin / name).symlink_to(shutil.which(name))
        (self.bin / 'python3').symlink_to(sys.executable)
        docker = self.bin / 'docker'
        docker.write_text(f'#!{sys.executable} -I\nfrom runpy import run_path\n'
                          f'run_path({str(Path(__file__).resolve())!r})["fake_docker"]()\n')
        docker.chmod(0o700)

    def calls(self):
        path = self.root / 'calls'
        return path.read_text().splitlines() if path.exists() else []

    def rotate(self, *args, fail_at='', compose_file='docker-compose.prod.yml', trace=False, **env):
        command = ['bash', *(['-x'] if trace else []), 'scripts/rotate-secrets.sh']
        if fail_at in ('sync', 'replace', 'backup'):
            # Inject filesystem failures only in the disposable helper process.
            command = [sys.executable, '-I', '-c', """
import os, pathlib, runpy, sys, unittest.mock as mock

def fail_backup(event, args):
    if event == 'open' and str(args[0]).startswith('.env.bak.'):
        raise OSError('fixture-current-value')

fault = os.environ['FAIL_AT']
if fault == 'backup':
    sys.addaudithook(fail_backup)
elif fault == 'sync':
    os.fsync = mock.Mock(side_effect=OSError('fixture-current-value'))
else:
    pathlib.Path.replace = mock.Mock(side_effect=OSError('fixture-current-value'))
runpy.run_path('scripts/rotate_secrets.py', run_name='__main__')
"""]
        result = subprocess.run(
            [*command, *args], cwd=self.root,
            env=dict(PATH=str(self.bin), FAIL_AT=fail_at, EXPECTED_FILE=compose_file, **env),
            input='', text=True, capture_output=True, timeout=10,
        )
        for stream in (result.stdout, result.stderr):
            self.assertFalse(OLD in stream or 'fixture-cache' in stream or re.search(r'[a-f0-9]{48}', stream),
                             'Rotation output contained a credential marker')
        return result

    def test_preview_describes_steps_without_secrets_or_side_effects(self):
        result = self.rotate('--dry-run')
        self.assertEqual(result.returncode, 0)
        for label in ('dry-run', 'postgres', 'redis', '.env'):
            self.assertIn(label, result.stdout.lower())
        self.assertNotIn('PGPASSWORD', result.stdout)
        self.assertFalse(self.calls())
        self.assertEqual(self.env_file.read_text(), self.original)
        self.assertEqual(list(self.root.glob('.env*')), [self.env_file])

    def test_rotation_uses_literal_arguments_and_updates_only_the_two_passwords(self):
        filename = 'custom compose.yml'
        (self.root / filename).touch()
        before = ('# REDIS_PASSWORD=ignored\n' + self.original + 'OTHER=a=b').replace('\n', '\r\n').encode()
        self.env_file.write_bytes(before)
        result = self.rotate('--yes', '-f', filename, compose_file=filename, trace=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls()[-4:], ['probe', 'redis', 'redis', 'readiness'])
        backup, = self.root.glob('.env.bak.*')
        self.assertEqual(backup.read_bytes(), before)
        self.assertRegex(self.env_file.read_bytes(), rb'^# REDIS_PASSWORD=ignored\r\nPOSTGRES_PASSWORD=[a-f0-9]{48}\r\n'
                         rb'REDIS_PASSWORD=[a-f0-9]{48}\r\nOTHER=a=b$')
        self.assertEqual(self.env_file.stat().st_mode & 0o777, 0o600)
        self.assertFalse(self.pending.exists())

    def test_preflight_failure_stops_before_rotation(self):
        for failure in ('ps', 'empty', 'config', 'trust', 'unavailable', 'sync', 'backup'):
            with self.subTest(failure=failure):
                result = self.rotate('--yes', fail_at=failure)
                self.assertNotEqual(result.returncode, 0)
                if failure in ('ps', 'empty'):
                    self.assertIn('not running', result.stderr)
                self.assertNotIn('change', self.calls())
                self.assertEqual(self.env_file.read_text(), self.original)
                self.assertEqual(list(self.root.glob('.env*')), [self.env_file])

    def test_refuses_missing_duplicate_or_overridden_settings(self):
        for invalid in ('REDIS_PASSWORD=alone\n', self.original + 'POSTGRES_PASSWORD=extra\n',
                        self.original + 'export REDIS_PASSWORD=extra\n', self.original.replace(OLD, '')):
            with self.subTest(setting=invalid.split('=')[0]):
                self.env_file.write_text(invalid)
                self.assertNotEqual(self.rotate('-y').returncode, 0)
                self.assertEqual(self.env_file.read_text(), invalid)
        self.env_file.write_text(self.original)
        self.assertNotEqual(self.rotate('-y', POSTGRES_PASSWORD=OLD).returncode, 0)
        self.assertNotIn('change', self.calls())

    def test_concurrent_rotation_and_symlink_are_refused(self):
        directory = os.open(self.root, os.O_RDONLY)
        try:
            fcntl.flock(directory, fcntl.LOCK_EX)
            self.assertNotEqual(self.rotate('-y').returncode, 0)
        finally:
            os.close(directory)
        other = self.env_file.rename(self.root / 'another-file')
        self.env_file.symlink_to(other)
        self.assertNotEqual(self.rotate('-y').returncode, 0)
        self.assertFalse(self.calls())
        self.assertEqual(other.read_text(), self.original)

    def check_recovery(self, failure):
        result = self.rotate('-y', fail_at=failure, trace=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('--resume', result.stderr)
        self.assertNotIn('Done.', result.stdout)
        if failure in ('change', 'lost_reply', 'up', 'redis', 'readiness'):
            self.assertEqual(result.returncode, 23)
        candidate = (self.pending / 'next.env').read_text()
        backup, = self.root.glob('.env.bak.*')
        self.assertEqual(backup.read_text(), self.original)
        published = failure in ('up', 'redis', 'noauth', 'open_cache', 'readiness')
        self.assertTrue(self.env_file.read_text() == (candidate if published else self.original))
        committed = failure not in ('change', 'no_effect')
        self.assertEqual(self.database.read_text() != OLD, committed)
        self.assertNotEqual(self.rotate('--yes').returncode, 0)
        attempts = self.calls().count('change')
        resumed = self.rotate('--yes', '--resume')
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        self.assertEqual(self.calls().count('change'), attempts + int(not committed))
        self.assertTrue(self.env_file.read_text() == candidate)
        self.assertFalse(self.pending.exists())
        self.assertTrue(backup.exists())

    def test_resume_after_a_refused_database_change(self):
        self.check_recovery('change')

    def test_resume_after_an_ineffective_database_change(self):
        self.check_recovery('no_effect')

    def test_resume_after_a_lost_database_reply(self):
        self.check_recovery('lost_reply')

    def test_resume_after_failed_atomic_replacement(self):
        self.check_recovery('replace')

    def test_resume_after_failed_recreation(self):
        self.check_recovery('up')

    def test_resume_after_failed_redis_check(self):
        self.check_recovery('redis')

    def test_resume_after_rejected_redis_password(self):
        self.check_recovery('noauth')

    def test_resume_after_redis_accepting_both_passwords(self):
        self.check_recovery('open_cache')

    def test_resume_after_failed_readiness(self):
        self.check_recovery('readiness')

    def test_resume_requires_matching_private_state_and_unambiguous_authentication(self):
        self.assertEqual(self.rotate('-y', fail_at='lost_reply').returncode, 23)
        saved = self.pending / 'next.env'
        candidate = saved.read_bytes()
        (self.root / 'other.yml').touch()
        self.assertNotEqual(self.rotate('-y', '--resume', '-f', 'other.yml', compose_file='other.yml').returncode, 0)
        for failure in ('trust', 'unavailable'):
            self.assertNotEqual(self.rotate('-y', '--resume', fail_at=failure).returncode, 0)
        saved.chmod(0o644)
        self.assertNotEqual(self.rotate('-y', '--resume').returncode, 0)
        saved.chmod(0o600)
        self.env_file.write_text(self.original + 'OTHER=changed\n')
        self.assertNotEqual(self.rotate('-y', '--resume').returncode, 0)
        self.assertEqual(saved.read_bytes(), candidate)
        self.assertEqual(self.calls().count('change'), 1)
        self.assertNotIn('up', self.calls())


class StartupOutputTests(unittest.TestCase):
    def test_weak_password_policy_never_prints_the_value(self):
        weak = 'change_this_password'
        for value, debug, strict, expected in (
            (weak, False, False, 'warning'),
            (weak, False, True, 'error'),
            (weak, True, True, 'silent'),
            ('fixture-strong-value', False, True, 'silent'),
        ):
            with self.subTest(expected=expected, debug=debug), tempfile.TemporaryDirectory() as tmp:
                result = subprocess.run(
                    [sys.executable, '-I', '-S', str(ROOT / 'backend/config/settings.py')],
                    env=dict(DATA_DIR=tmp, MEDIA_ROOT=tmp, DJANGO_SECRET_KEY='fixture-only',
                             DJANGO_DEBUG=str(debug), SW_ENFORCE_STRONG_PASSWORD=str(strict),
                             SW_PASSWORD=value), cwd=tmp, text=True, capture_output=True, timeout=10,
                )
                self.assertFalse(value in result.stdout or value in result.stderr,
                                 'Startup output contained the bootstrap value')
                self.assertEqual(result.returncode, 1 if expected == 'error' else 0)
                self.assertEqual('known-weak default' in result.stderr, expected != 'silent')
                self.assertEqual('ValueError' in result.stderr, expected == 'error')
