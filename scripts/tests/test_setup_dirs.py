import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cookie = self.root / 'cookies.txt'
        self.sudo = self.root / 'sudo'
        self.stub('exec "$@"')

    def stub(self, body):
        self.sudo.write_text('#!/bin/bash\n' + body + '\n')
        self.sudo.chmod(0o700)

    def run_setup(self, success=False):
        result = subprocess.run(['bash', ROOT / 'setup-dirs.sh'], cwd=self.root,
                                env={'PATH': f'{self.root}:/usr/bin:/bin'}, capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, success, result.stderr)
        self.assertEqual('successfully' in result.stdout, success)

    def test_refused(self):
        self.stub('exit 11')
        self.run_setup()

    def test_false_success(self):
        self.cookie.touch(mode=0o644)
        self.cookie.chmod(0o644)
        self.stub('exit 0')
        self.run_setup()

    def test_invalid_types(self):
        self.cookie.mkdir()
        self.run_setup()
        self.cookie.rmdir()
        self.cookie.symlink_to(self.root / 'missing')
        self.run_setup()
        self.assertFalse((self.root / 'missing').exists())

    def test_mount_link(self):
        (self.root / 'audio').symlink_to(self.root)
        self.run_setup()
        self.assertFalse(self.cookie.exists())

    @unittest.skipUnless((os.getuid(), os.getgid()) == (1000, 1000), 'needs the container identity')
    def test_seed_and_repeat(self):
        (self.root / 'cookies.txt.example').write_text('template')
        self.run_setup(True)
        self.assertEqual(self.cookie.read_text(), 'template')
        self.cookie.write_text('existing')
        item = self.root / 'audio/track'
        item.write_text('preserve')
        item.chmod(0o400)
        self.run_setup(True)
        self.assertEqual(self.cookie.read_text(), 'existing')
        self.assertEqual(self.cookie.stat().st_mode & 0o777, 0o600)
        self.assertEqual(item.read_text(), 'preserve')
        self.assertEqual(item.stat().st_mode & 0o777, 0o400)

    def test_boot_stops_before_spool(self):
        script = (ROOT / 'docker_assets/run.sh').read_text().split('# Ensure data directories exist and are writable')[1].split('# Give this boot')[0]
        script = script.replace('/app/', str(self.root) + '/')
        result = subprocess.run(['bash', '-c', script + '\nexit 0'], cwd=self.root, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b'ERROR', result.stderr)
