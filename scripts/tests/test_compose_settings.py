"""Render both Compose variants with synthetic settings and no Docker daemon."""
import json
import os
import runpy
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SECOND = 'https://second.example.test'
PRIMARY = 'https://primary.example.test'


class ComposeSettingsTests(unittest.TestCase):
    def render(self, prod, **options):
        name = 'docker-compose.prod.yml' if prod else 'docker-compose.yml'
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copy(ROOT / name, tmp)
            env = dict(PATH=os.environ['PATH'], HOME=tmp, SW_HOST=PRIMARY, SW_PASSWORD='fixture',
                       POSTGRES_PASSWORD='fixture', REDIS_PASSWORD='fixture', DJANGO_SECRET_KEY='fixture',
                       **options)
            output = subprocess.check_output(
                ['docker', 'compose', '-p', 'settings', '-f', name, 'config', '--format', 'json'],
                env=env, cwd=tmp, timeout=15)
            config = json.loads(output)
            app = config['services']['soundwave']['environment']
            for key in ('DATA_DIR', 'MEDIA_ROOT', 'UPLOAD_TEMP_DIR', 'EXPORT_SCRATCH_DIR'):
                app[key] = str(Path(tmp) / key)
            with patch.dict(os.environ, app, clear=True):
                loaded = runpy.run_path(ROOT / 'backend/config/settings.py')
            return config, loaded

    def test_secondary_origin_and_policy(self):
        for prod in (False, True):
            with self.subTest(prod=prod):
                _, s = self.render(prod, CORS_ORIGINS=SECOND, TOKEN_EXPIRY_HOURS='23',
                                   SECURE_COOKIES='auto', ALLOW_LOCAL_NETWORK='true', LOCAL_NETWORK_IPS='192.0.2.1')
                self.assertIn(SECOND, s['CORS_ALLOWED_ORIGINS'])
                self.assertIn(SECOND, s['CSRF_TRUSTED_ORIGINS'])
                self.assertIn(SECOND, s['PASSKEY_ALLOWED_ORIGINS'])
                self.assertIn(PRIMARY, s['PASSKEY_ALLOWED_ORIGINS'])
                self.assertIn('192.0.2.1', s['ALLOWED_HOSTS'])
                self.assertEqual(s['TOKEN_EXPIRY_HOURS'], 23)
                self.assertTrue(s['SESSION_COOKIE_SECURE'] and s['CSRF_COOKIE_SECURE'])

    def test_existing_origins_and_networks(self):
        for prod in (False, True):
            with self.subTest(prod=prod):
                config, s = self.render(prod, CORS_ALLOWED_ORIGINS=SECOND, CORS_ORIGINS='https://ignored.test')
                self.assertEqual(s['CORS_ALLOWED_ORIGINS'], [SECOND])
                self.assertEqual(s['SESSION_COOKIE_SECURE'], prod)
                for service in ('soundwave-pg', 'soundwave-redis'):
                    store = config['services'][service]
                    self.assertFalse(store.get('ports'))
                    network = 'datastore' if prod else 'default'
                    self.assertEqual(list(store['networks']), [network])
                    self.assertIn(network, config['services']['soundwave']['networks'])
                    self.assertEqual(config['networks'][network].get('internal', False), prod)
