"""SW-001: keep credentials out of rotation and startup transcripts.

Run from the checkout with python3 -m unittest discover -s backend/common/tests -p test_operator_output.py
"""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
OLD = 'fixture-current-value'
NEW_PG = 'ac13ef' * 8
NEW_REDIS = 'bd24fa' * 8


class RotationOutputTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / 'scripts').mkdir()
        shutil.copy(ROOT / 'scripts/rotate-secrets.sh', self.root / 'scripts')
        (self.root / 'docker-compose.prod.yml').touch()
        self.env_file = self.root / '.env'
        self.original = f'POSTGRES_PASSWORD={OLD}\nREDIS_PASSWORD=fixture-cache\n'
        self.env_file.write_text(self.original)

        # Only these programs exist on the child's PATH. Never fall back to a real Docker client.
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        for name in ('bash', 'dirname', 'grep', 'head', 'cut', 'cp', 'date', 'sed', 'rm', 'chmod'):
            (self.bin / name).symlink_to(shutil.which(name))
        self.stub('openssl', """
            if [[ -e generated ]]; then echo "$NEXT_REDIS"; else echo "$NEXT_PG"; fi
            echo generated >> generated
        """)
        self.stub('docker', """
            echo "$4" >> calls
            [[ "$1" == compose && "$2" == -f && "$3" == "$EXPECTED_FILE" ]] || exit 20
            if [[ "$4" == "$FAIL_AT" ]]; then
                echo "$CURRENT"
                echo "$NEXT_PG $NEXT_REDIS" >&2
                exit 23
            fi
            if [[ "$4" == exec ]]; then
                [[ "$PGPASSWORD" == "$CURRENT" && "$*" == *" -e PGPASSWORD "* ]] || exit 21
                [[ "$*" != *"$CURRENT"* && "$*" != *"$NEXT_PG"* ]] || exit 22
                read -r sql
                [[ "$sql" == *"$NEXT_PG"* ]] || exit 24
            fi
        """)

    def stub(self, name, body):
        tool = self.bin / name
        tool.write_text('#!/bin/bash\n' + body)
        tool.chmod(0o700)

    def rotate(self, *args, fail_at='', compose_file='docker-compose.prod.yml', trace=False):
        shell = ['bash', '-x'] if trace else ['bash']
        result = subprocess.run(
            [*shell, 'scripts/rotate-secrets.sh', *args], cwd=self.root,
            env=dict(PATH=str(self.bin), CURRENT=OLD, NEXT_PG=NEW_PG, NEXT_REDIS=NEW_REDIS,
                     FAIL_AT=fail_at, EXPECTED_FILE=compose_file),
            input='', text=True, capture_output=True, timeout=10,
        )
        for stream in (result.stdout, result.stderr):
            self.assertFalse(any(s in stream for s in (OLD, NEW_PG, NEW_REDIS, 'fixture-cache')),
                             'Rotation output contained a credential marker')
        return result

    def test_preview_describes_steps_without_secrets_or_side_effects(self):
        result = self.rotate('--dry-run')
        self.assertEqual(result.returncode, 0)
        for label in ('dry-run', 'postgres', 'redis', '.env'):
            self.assertIn(label, result.stdout.lower())
        self.assertNotIn('PGPASSWORD', result.stdout)
        self.assertFalse((self.root / 'calls').exists())
        self.assertFalse((self.root / 'generated').exists())
        self.assertEqual(self.env_file.read_text(), self.original)
        self.assertFalse(list(self.root.glob('.env.bak.*')))

    def test_rotation_uses_literal_arguments_and_updates_the_fixture(self):
        filename = 'custom compose.yml'
        (self.root / filename).touch()
        result = self.rotate('--yes', '-f', filename, compose_file=filename, trace=True)
        self.assertEqual(result.returncode, 0)
        self.assertEqual((self.root / 'calls').read_text().splitlines(), ['ps', 'exec', 'up'])
        backup, = self.root.glob('.env.bak.*')
        self.assertEqual(backup.read_text(), self.original)
        self.assertEqual(self.env_file.read_text(), f'POSTGRES_PASSWORD={NEW_PG}\nREDIS_PASSWORD={NEW_REDIS}\n')

    def test_preflight_failure_stops_before_rotation(self):
        result = self.rotate('--yes', fail_at='ps')
        self.assertEqual(result.returncode, 1)
        self.assertIn('not running', result.stderr)
        self.assertEqual((self.root / 'calls').read_text().splitlines(), ['ps'])
        self.assertEqual(self.env_file.read_text(), self.original)

    def test_database_failure_is_redacted_and_stops_before_writing(self):
        result = self.rotate('-y', fail_at='exec')
        self.assertEqual(result.returncode, 23)
        self.assertIn('Postgres', result.stderr)
        self.assertEqual((self.root / 'calls').read_text().splitlines(), ['ps', 'exec'])
        self.assertEqual(self.env_file.read_text(), self.original)
        self.assertFalse(list(self.root.glob('.env.bak.*')))

    def test_restart_failure_is_redacted_and_keeps_backup(self):
        result = self.rotate('--yes', fail_at='up')
        self.assertEqual(result.returncode, 23)
        self.assertIn('ERROR', result.stderr)
        self.assertNotIn('Done.', result.stdout)
        backup, = self.root.glob('.env.bak.*')
        self.assertEqual(backup.read_text(), self.original)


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
