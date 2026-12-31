"""SW-006. Run with python3 -m unittest discover -s scripts/tests -p test_instance_roundtrip.py.

Only Compose and PostgreSQL are simulated. The scripts, tar, file verification and
promotion run against private temporary directories, without a Docker client.
"""

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest


SCRIPTS = Path(__file__).resolve().parents[1]
DUMP = b'fixture database dump'


def fake_docker():
    args = sys.argv[1:]
    if args[0] == 'inspect':
        print('fixture-image')
        return
    assert args[0] == 'compose'
    args.pop(0)
    if args[0] == '-f':
        del args[:2]
    running = Path('running')
    database = Path('database')
    staging = Path('staging-database')
    fault = os.environ.get('FAIL', '')

    def record(action):
        with Path('calls').open('a') as log:
            print(action, file=log)
        if action in fault.split(','):
            print(f'Injected {action} failure', file=sys.stderr)
            sys.exit(42 if action == 'start' else 23)

    if args[0] == 'ps':
        if running.exists():
            print('fixture-instance')
        if '--status' in args and fault == 'status':
            sys.exit(25)
    elif args[0] == 'up':
        record('up')
    elif args == ['stop', 'soundwave']:
        record('stop')
        running.unlink(missing_ok=True)
    elif args == ['start', 'soundwave']:
        record('start')
        if fault != 'start-noop':
            running.touch()
    elif args[0] == 'run':
        assert args[1:5] == ['--rm', '--no-deps', '-T', '--entrypoint'] and args[6] == 'soundwave'
        tool, command = args[5], args[7:]
        assert tool in ('python', 'python3', 'tar') or (tool == 'cat' and command == ['/app/cookies.txt'])
        action = command[2] if tool.startswith('python') else tool
        record(action)
        if action == 'check' and fault == 'late-entry':
            Path('data/.late').write_bytes(b'unrelated')
        if action == 'promote' and fault == 'corrupt':
            (Path('audio') / ('.' + command[3]) / 'files/song').write_bytes(b'changed')
        # The current directory represents /app, including both bind mounts.
        os.execvp(tool, [tool, *(arg.replace('/app', '.') for arg in command)])
    elif args[:3] == ['exec', '-T', 'soundwave']:
        print('fixture-version')
    elif args[:3] == ['exec', '-T', 'soundwave-pg']:
        command = ' '.join(args[3:])
        if 'postgres --version' in command:
            print('PostgreSQL 16')
        elif 'pg_dump' in command:
            assert not running.exists()
            record('dump')
            sys.stdout.buffer.write(database.read_bytes())
        elif 'createdb' in command:
            record('createdb')
            staging.touch(exist_ok=False)
        elif 'dropdb' in command:
            record('dropdb')
            staging.unlink(missing_ok=True)
        elif 'pg_restore' in command:
            record('import')
            assert staging.exists() and '--single-transaction' in command and '--exit-on-error' in command
            staging.write_bytes(sys.stdin.buffer.read())
        elif 'psql' in command:
            sql = sys.stdin.read().lower()
            if 'alter database' in sql:
                if fault == 'late-child':
                    Path('data/avatars/unrelated').write_bytes(b'new')
                    sys.exit(23)
                record('swap')
                assert staging.read_bytes() == DUMP and not database.exists()
                staging.rename(database)
                if fault == 'lost-ack':
                    sys.exit(23)
            elif 'pg_namespace' in sql and 'pg_depend' in sql:
                record('preflight')
                print(int(database.exists()))
            elif 'pg_database' in sql:
                record('probe')
                print(int(staging.exists()))
            else:
                raise AssertionError(sql)
        else:
            raise AssertionError(command)
    else:
        raise AssertionError(args)


class InstanceRoundtripTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.source, self.target = root / 'source', root / 'target'
        for instance in (self.source, self.target):
            instance.mkdir()
            for folder in ('audio', 'data', 'scripts'):
                (instance / folder).mkdir()
            for name in ('backup-instance.sh', 'restore-instance.sh', 'instance_files.py'):
                if (SCRIPTS / name).exists():
                    shutil.copy(SCRIPTS / name, instance / 'scripts')
        (self.source / 'database').write_bytes(DUMP)
        (self.source / 'running').touch()
        self.bin = root / 'bin'
        self.bin.mkdir()
        for name in ('bash', 'sh', 'mkdir', 'rmdir', 'dirname', 'cat', 'tr', 'date', 'tar',
                     'sha256sum', 'mktemp', 'cmp', 'rm', 'cp', 'grep'):
            (self.bin / name).symlink_to(shutil.which(name))
        for name in ('python', 'python3'):
            (self.bin / name).symlink_to(sys.executable)
        docker = self.bin / 'docker'
        docker.write_text(f'#!{sys.executable} -I\nfrom runpy import run_path\n'
                          f'run_path({str(Path(__file__).resolve())!r})["fake_docker"]()\n')
        docker.chmod(0o700)

    def _run(self, directory, *args, fail='', success=True):
        result = subprocess.run(
            ['bash', *args], cwd=directory, input=b'', capture_output=True, timeout=20,
            env={'PATH': str(self.bin), 'HOME': str(directory), 'TMPDIR': str(directory), 'FAIL': fail},
        )
        self.assertEqual(result.returncode == 0, success, (result.stdout, result.stderr))
        return result

    def _backup(self):
        self._run(self.source, 'scripts/backup-instance.sh', '--output', 'saved copies')
        self.assertTrue((self.source / 'running').exists())
        self.backup, = (self.source / 'saved copies').iterdir()

    def _restore(self, **kwargs):
        (self.target / 'calls').write_text('')
        self._run(self.target, 'scripts/restore-instance.sh', str(self.backup), **kwargs)
        return (self.target / 'calls').read_text().splitlines()

    def _checksums(self, legacy=False):
        files = ['database.dump', 'files.tar']
        if not legacy:
            files.append('MANIFEST.sha256')
        return ''.join(f'{hashlib.sha256((self.backup / name).read_bytes()).hexdigest()}  {name}\n' for name in files)

    def _assert_clean(self):
        self.assertFalse((self.target / 'database').exists())
        self.assertFalse((self.target / 'staging-database').exists())
        for mount in ('audio', 'data'):
            self.assertEqual(list((self.target / mount).iterdir()), [])

    def test_empty_round_trip_includes_the_empty_manifest_in_archive_checksums(self):
        self._backup()
        self.assertEqual((self.backup / 'MANIFEST.sha256').read_bytes(), b'')
        self._restore()
        self.assertEqual((self.backup / 'ARCHIVES.sha256').read_text(), self._checksums())
        self.assertEqual((self.target / 'database').read_bytes(), DUMP)
        for mount in ('audio', 'data'):
            self.assertEqual(list((self.target / mount).iterdir()), [])

    def test_populated_round_trip_preserves_bytes_and_unusual_names(self):
        paths = ['audio/a song\nwith a newline', 'audio/Șir\\track', 'data/avatars/.hidden', 'audio/a\rb']
        for i, path in enumerate(paths):
            (self.source / path).parent.mkdir(exist_ok=True)
            (self.source / path).write_bytes(bytes([i, 0, 255]))
        self._backup()
        expected = subprocess.check_output(
            [shutil.which('gnusha256sum') or 'sha256sum', *sorted(paths, key=os.fsencode)], cwd=self.source)
        self.assertEqual((self.backup / 'MANIFEST.sha256').read_bytes(), expected)
        self.assertEqual((self.backup / 'ARCHIVES.sha256').read_text(), self._checksums())
        self._restore()
        for path in paths:
            self.assertEqual((self.target / path).read_bytes(), (self.source / path).read_bytes())
        self.assertEqual((self.target / 'database').read_bytes(), DUMP)
        self.assertNotIn('import', self._restore(success=False))

    def test_legacy_archive_with_only_a_marker_can_be_recovered(self):
        (self.source / 'data/.gitignore').write_text('avatars/\n')
        self._backup()
        (self.backup / 'ARCHIVES.sha256').write_text(self._checksums(legacy=True))
        self.assertNotIn('import', self._restore(success=False))
        self._assert_clean()
        version = self.backup / 'VERSION'
        version.write_text(version.read_text().replace('backup_format=2\n', ''))
        self._restore()
        self.assertEqual((self.target / 'data/.gitignore').read_text(), 'avatars/\n')

    def test_files_changed_between_inventory_and_archive_fail_before_import(self):
        (self.source / 'audio/song').write_bytes(b'first')
        self._backup()
        archive = self.backup / 'files.tar'
        with tarfile.open(archive) as tar:
            offset = tar.getmember('audio/song').offset_data
        with archive.open('r+b') as stream:
            stream.seek(offset)
            stream.write(b'later')
        (self.backup / 'ARCHIVES.sha256').write_text(self._checksums())
        self.assertNotIn('import', self._restore(success=False))
        self._assert_clean()

    def test_unrelated_archive_members_and_links_are_refused(self):
        self._backup()
        archive = self.backup / 'files.tar'
        original = archive.read_bytes()
        for path, kind in [('unexpected', tarfile.REGTYPE), ('audio/link', tarfile.SYMTYPE)]:
            with self.subTest(path=path):
                archive.write_bytes(original)
                with tarfile.open(archive, 'a') as tar:
                    member = tarfile.TarInfo(path)
                    member.type = kind
                    if kind == tarfile.SYMTYPE:
                        member.linkname = 'song'
                    tar.addfile(member)
                (self.backup / 'ARCHIVES.sha256').write_text(self._checksums())
                self.assertNotIn('import', self._restore(success=False))
                self._assert_clean()
                self.assertFalse((self.target / 'unexpected').exists())
        with tarfile.open(archive, 'w') as tar:
            tar.add(self.source / 'audio', arcname='audio')
        (self.backup / 'ARCHIVES.sha256').write_text(self._checksums())
        self.assertNotIn('import', self._restore(success=False))
        self._assert_clean()

    def test_backup_restarts_source_when_inventory_fails(self):
        (self.source / 'audio/link').symlink_to('missing')
        result = self._run(self.source, 'scripts/backup-instance.sh', success=False)
        self.assertIn(b'Backup failed', result.stderr)
        self.assertNotIn(b'Backup written', result.stdout)
        self.assertTrue((self.source / 'running').exists())
        self.assertEqual((self.source / 'database').read_bytes(), DUMP)
        self.assertFalse(list((self.source / 'backups').glob('*/ARCHIVES.sha256')))

    def test_failed_restart_reports_and_preserves_a_restorable_backup(self):
        (self.source / 'audio/song').write_bytes(b'original')
        (self.source / '.env').write_bytes(b'FIXTURE=private-settings')
        (self.source / 'cookies.txt').write_bytes(b'private-cookie')
        result = self._run(self.source, 'scripts/backup-instance.sh', '--output', 'saved copies', '--include-secrets',
                           fail='start', success=False)
        self.assertEqual(result.returncode, 42)
        self.assertNotIn(b'Backup written', result.stdout)
        self.assertIn(b'Archive complete', result.stderr)
        self.assertIn(b'SoundWave restart', result.stderr)
        self.assertFalse((self.source / 'running').exists())
        self.assertEqual((self.source / 'calls').read_text().splitlines().count('start'), 1)
        self.backup, = (self.source / 'saved copies').iterdir()
        self.assertIn(os.fsencode(self.backup.relative_to(self.source)), result.stderr)
        for name in ('.env', 'cookies.txt'):
            contents = (self.source / name).read_bytes()
            self.assertEqual((self.backup / 'secrets' / name).read_bytes(), contents)
            self.assertNotIn(contents, result.stdout + result.stderr)
        self.assertEqual((self.backup / 'ARCHIVES.sha256').read_text(), self._checksums())
        self._restore()
        self.assertEqual((self.target / 'database').read_bytes(), DUMP)
        self.assertEqual((self.target / 'audio/song').read_bytes(), b'original')

    def test_failed_copy_and_restart_report_both_and_keep_copy_exit_status(self):
        result = self._run(self.source, 'scripts/backup-instance.sh', fail='tar,start', success=False)
        self.assertEqual(result.returncode, 23)
        self.assertIn(b'Injected tar failure', result.stderr)
        self.assertIn(b'Backup failed (exit 23)', result.stderr)
        self.assertIn(b'SoundWave restart', result.stderr)
        self.assertIn(b'exit 42', result.stderr)
        self.assertNotIn(b'Backup written', result.stdout)
        self.assertNotIn(b'Archive complete', result.stderr)
        self.assertFalse((self.source / 'running').exists())
        self.assertFalse(list((self.source / 'backups').glob('*/ARCHIVES.sha256')))
        self.assertEqual((self.source / 'calls').read_text().splitlines().count('start'), 1)

    def test_successful_start_without_a_running_source_is_a_failure(self):
        result = self._run(self.source, 'scripts/backup-instance.sh', fail='start-noop', success=False)
        self.assertFalse((self.source / 'running').exists())
        self.assertIn(b'SoundWave restart', result.stderr)
        self.assertIn(b'Archive complete', result.stderr)
        self.assertNotIn(b'Backup written', result.stdout)

    def test_failed_status_check_cannot_confirm_restart_even_with_output(self):
        result = self._run(self.source, 'scripts/backup-instance.sh', fail='status', success=False)
        self.assertEqual(result.returncode, 25)
        self.assertTrue((self.source / 'running').exists())
        self.assertIn(b'Archive complete', result.stderr)
        self.assertNotIn(b'Backup written', result.stdout)

    def test_unexpected_destination_entries_are_never_ignored(self):
        self._backup()
        for name in ('data/.gitignore', 'data/.hidden', 'audio/unexpected-directory'):
            with self.subTest(name=name):
                entry = self.target / name
                if name.startswith('audio'):
                    entry.mkdir()
                else:
                    entry.write_bytes(b'original')
                calls = self._restore(success=False)
                self.assertNotIn('import', calls)
                self.assertNotIn('createdb', calls)
                if entry.is_dir():
                    entry.rmdir()
                else:
                    self.assertEqual(entry.read_bytes(), b'original')
                    entry.unlink()
                self._assert_clean()

    def test_running_or_populated_destination_is_untouched(self):
        self._backup()
        (self.target / 'running').touch()
        self.assertNotIn('import', self._restore(success=False))
        self.assertTrue((self.target / 'running').exists())
        (self.target / 'running').unlink()
        (self.target / 'database').write_bytes(b'previous database')
        self.assertNotIn('import', self._restore(success=False))
        self.assertEqual((self.target / 'database').read_bytes(), b'previous database')

    def test_destination_changed_during_staging_blocks_import(self):
        self._backup()
        calls = self._restore(fail='late-entry', success=False)
        self.assertNotIn('import', calls)
        self.assertNotIn('createdb', calls)
        self.assertEqual((self.target / 'data/.late').read_bytes(), b'unrelated')

    def test_rollback_leaves_unrelated_new_file_in_promoted_tree(self):
        (self.source / 'data/avatars').mkdir()
        (self.source / 'data/avatars/one').write_bytes(b'original')
        self._backup()
        calls = self._restore(fail='late-child', success=False)
        self.assertIn('rollback', calls)
        self.assertEqual((self.target / 'data/avatars/unrelated').read_bytes(), b'new')
        self.assertFalse((self.target / 'database').exists())
        self.assertFalse((self.target / 'staging-database').exists())

    def test_lost_confirmation_does_not_withdraw_files_after_commit(self):
        (self.source / 'audio/song').write_bytes(b'original')
        self._backup()
        calls = self._restore(fail='lost-ack', success=False)
        self.assertIn('probe', calls)
        self.assertNotIn('rollback', calls)
        self.assertNotIn('dropdb', calls)
        self.assertEqual((self.target / 'database').read_bytes(), DUMP)
        self.assertEqual((self.target / 'audio/song').read_bytes(), b'original')

    def test_recomputed_outer_hashes_cannot_hide_inconsistent_file_inventory(self):
        (self.source / 'audio/kept').write_bytes(b'original')
        self._backup()
        manifest = self.backup / 'MANIFEST.sha256'
        original = manifest.read_bytes()
        for damaged in (b'', b'0' * 64 + b'  audio/kept\n', original * 2, original + b'0' * 64 + b'  data/extra\n'):
            with self.subTest(damaged=damaged):
                manifest.write_bytes(damaged)
                (self.backup / 'ARCHIVES.sha256').write_text(self._checksums())
                self.assertNotIn('import', self._restore(success=False))
                self._assert_clean()
                self.assertEqual((self.source / 'audio/kept').read_bytes(), b'original')
                self.assertEqual((self.source / 'database').read_bytes(), DUMP)
                self.assertTrue((self.source / 'running').exists())
        manifest.write_bytes(original)
        (self.backup / 'ARCHIVES.sha256').write_text(self._checksums())
        self._restore()
        self.assertEqual((self.target / 'audio/kept').read_bytes(), b'original')

    def test_failures_before_database_swap_leave_empty_target_ready_to_retry(self):
        for name in ('audio/song', 'data/avatar'):
            (self.source / name).write_bytes(b'original')
        self._backup()
        for fail in ('import', 'promote', 'corrupt', 'swap'):
            with self.subTest(fail=fail):
                calls = self._restore(success=False, fail=fail)
                if fail == 'corrupt':
                    self.assertIn('promote', calls)
                    self.assertNotIn('swap', calls)
                else:
                    self.assertIn(fail, calls)
                self.assertIn('rollback', calls)
                self._assert_clean()
        self._restore()
        for name in ('audio/song', 'data/avatar'):
            self.assertEqual((self.target / name).read_bytes(), b'original')


if __name__ == '__main__':
    unittest.main()
