import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]


class DebugModeTests(unittest.TestCase):
    def test_settings_and_server_agree(self):
        source = (ROOT / 'docker_assets/run.sh').read_text()
        # Exercise the real selection blocks without launching databases or workers.
        script = source[:source.index('# Ensure data directories')]
        script += source[source.index('# Use gunicorn'):source.index('WEB_PID=')] + 'wait\n'
        with tempfile.TemporaryDirectory() as folder:
            for command in ('gunicorn', 'python'):
                stub = Path(folder, command)
                stub.write_text('#!/bin/bash\n'
                                'if [[ "$1" == config/settings.py ]]; then exec "$PYTHON" "$SETTINGS" "$2"; fi\n'
                                'echo "${0##*/} $*" > server\n')
                stub.chmod(0o700)
            env = dict(PATH=folder, PYTHON=sys.executable, SETTINGS=str(ROOT / 'backend/config/settings.py'),
                       DJANGO_SECRET_KEY='fixture', NUM_PROXIES='0')
            for key in ('DATA_DIR', 'MEDIA_ROOT', 'UPLOAD_TEMP_DIR', 'EXPORT_SCRATCH_DIR'):
                env[key] = str(Path(folder, key))
            for expected, values in [(False, (None, '', '0', 'False', 'FALSE', 'false')),
                                     (True, ('1', 'true', 'True', 'TRUE', 'TrUe')),
                                     (None, ('maybe', '2', ' true '))]:
                for value in values:
                    with self.subTest(value=value):
                        target = Path(folder, 'server')
                        target.unlink(missing_ok=True)
                        inputs = env if value is None else dict(env, DJANGO_DEBUG=value)
                        result = subprocess.run(['/bin/bash', '-c', script], env=inputs, cwd=folder,
                                                text=True, capture_output=True, timeout=5)
                        with patch.dict(os.environ, inputs, clear=True):
                            if expected is None:
                                self.assertNotEqual(result.returncode, 0)
                                self.assertFalse(target.exists())
                                with self.assertRaisesRegex(ValueError, 'DJANGO_DEBUG'):
                                    runpy.run_path(ROOT / 'backend/config/settings.py')
                            else:
                                self.assertEqual(result.returncode, 0, result.stderr)
                                self.assertTrue(target.read_text().startswith(
                                    'python manage.py runserver ' if expected else 'gunicorn config.wsgi:application '))
                                self.assertIs(runpy.run_path(ROOT / 'backend/config/settings.py')['DEBUG'], expected)
