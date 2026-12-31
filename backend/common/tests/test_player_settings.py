"""FIX-027. Exercise partial saves and both backup formats with the same player preferences."""

import json

from django.contrib import admin
from django.test import RequestFactory, TestCase
from rest_framework.test import APIClient

from appsettings import backup, backup_format
from channel.models import Channel
from user.models import Account, UserConfig
from user.serializers import UserConfigSerializer


CONFIG = '/api/user/config/'
RESTORE = '/api/appsettings/restore/'
GAINS = [-12, 12, 0.5, 0, 1, 2, 3, 4, 5, 6]
PRESET = {'id': 'mine', 'name': 'My mix', 'gains': GAINS, 'color': 'red'}
EXTRAS = {
    'equalizer': {
        'enabled': False, 'activePresetId': 'mine', 'gains': GAINS,
        'customPresets': [PRESET], 'display': {'compact': True},
    },
    'normalization': {'enabled': True, 'targetLufs': -16, 'extension': 123},
    'soundwave-channel-order': ['b', 'a'], 'future': {'nested': [None, True]},
}


def eq(**fields):
    return {'extra_settings': {'equalizer': fields}}


def definition(config):
    return {
        'app': 'soundwave', 'schema_version': 1, 'exported_at': '2026-01-01T00:00:00Z',
        'audio': [], 'playlists': [], 'smart_playlists': [],
        'channels': [{'channel_id': 'UC_test', 'channel_name': 'Synthetic'}],
        'user_config': config,
    }


class PlayerSettingsTests(TestCase):
    def setUp(self):
        self.owner = Account.objects.create_user('player_settings', 'player@example.test')
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def test_serializer_rejects_malformed_player_values(self):
        for edit in (
            {'volume': -1}, {'volume': 101}, {'volume': True}, {'volume': '10'},
            {'smart_shuffle_history_size': 4}, {'smart_shuffle_history_size': 51},
            {'seek_duration': 4}, {'seek_duration': 3.5}, {'repeat_mode': 'never'}, {'shuffle_enabled': 'yes'},
            {'extra_settings': {'equalizer': 'flat'}}, eq(enabled=1), eq(activePresetId=[]),
            eq(activePresetId='missing'), eq(customPresets=[{**PRESET, 'id': ''}]),
            eq(customPresets={}), eq(gains='0123456789'), eq(gains=GAINS[:-1]),
            eq(gains=GAINS + [0]), eq(customPresets=[None]), eq(customPresets=[PRESET, PRESET]),
            eq(customPresets=[{**PRESET, 'id': 'flat'}]), eq(customPresets=[{**PRESET, 'name': ' '}]),
            eq(customPresets=[{**PRESET, 'isCustom': 'yes'}]), eq(customPresets=[{'id': 'mix'}]),
            {'extra_settings': {'normalization': {'enabled': 'yes'}}},
            {'extra_settings': {'normalization': {'targetLufs': 100}}},
            {'extra_settings': {'keep_screen_on': 'false'}},
        ):
            with self.subTest(edit=edit):
                serializer = UserConfigSerializer(data=edit, partial=True)
                self.assertFalse(serializer.is_valid())
                self.assertIn(next(iter(edit)), serializer.errors)

    def test_gains_must_be_ten_finite_numbers_within_the_band_limits(self):
        for bad in (None, False, '0', -12.01, 12.1, float('inf'), float('nan'), 10**400):
            gains = [bad, *GAINS[1:]]
            for edit in (eq(gains=gains), eq(customPresets=[{**PRESET, 'gains': gains}])):
                with self.subTest(edit=edit):
                    self.assertFalse(UserConfigSerializer(data=edit, partial=True).is_valid())

    def test_invalid_first_post_neither_creates_a_row_nor_updates_existing_preferences(self):
        rows = UserConfig.objects.filter(user=self.owner)
        self.assertFalse(rows.exists())
        response = self.client.post(CONFIG, {'theme': 'green', 'volume': 200}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('volume', response.json())
        self.assertFalse(rows.exists())
        config = UserConfig.objects.create(user=self.owner, extra_settings=EXTRAS)
        response = self.client.post(CONFIG, {'volume': 0, **eq(customPresets={})}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(rows.get().updated_at, config.updated_at)
        self.assertEqual(rows.get().extra_settings, EXTRAS)

    def test_admin_preference_form_uses_the_same_limits(self):
        request = RequestFactory().get('/')
        request.user = Account.objects.create_superuser('editor', 'editor@example.test', 'Settings_test_27')
        form = admin.site.get_model_admin(UserConfig).get_form(request)
        values = {'user': self.owner.pk, 'theme': 'dark', 'repeat_mode': 'none', 'audio_quality': 'original'}
        invalid = form(data={**values, 'volume': '101', 'extra_settings': '{"equalizer":{"gains":[]}}'})
        self.assertEqual(set(invalid.errors), {'volume', 'extra_settings'})
        valid = form(data={**values, 'volume': '0', 'extra_settings': json.dumps(EXTRAS)})
        self.assertTrue(valid.is_valid(), valid.errors)

    def test_valid_boundaries_partial_edits_and_extensions_round_trip(self):
        for volume, history, step in ((0, 5, 3), (100, 50, 5), (45, 17, 10)):
            edit = {'volume': volume, 'smart_shuffle_history_size': history, 'seek_duration': step}
            response = self.client.post(CONFIG, {**edit, 'extra_settings': EXTRAS}, format='json')
            self.assertEqual(response.status_code, 200, response.content)
            saved = response.json()['config']
            self.assertEqual({key: saved[key] for key in edit}, edit)
        self.assertTrue(UserConfigSerializer(data=eq(gains=GAINS), partial=True).is_valid())
        self.assertTrue(UserConfigSerializer(data=eq(activePresetId='custom', gains=GAINS), partial=True).is_valid())
        response = self.client.post(CONFIG, {'repeat_mode': 'one'}, format='json')
        self.assertEqual(response.json()['config']['extra_settings'], EXTRAS)
        exported = self.client.post('/api/appsettings/backup/').json()
        UserConfig.objects.filter(user=self.owner).update(extra_settings={})
        self.assertEqual(self.client.post(RESTORE, exported, format='json').status_code, 200)
        self.assertEqual(self.client.get(CONFIG).json()['extra_settings'], EXTRAS)

    def test_invalid_settings_stop_preview_and_apply_before_any_mutation(self):
        config = UserConfig.objects.create(user=self.owner, extra_settings=EXTRAS)
        for edit in (
            {'volume': 101}, {'smart_shuffle_history_size': 0}, {'seek_duration': 8},
            {'repeat_mode': 'unknown'}, eq(gains='0123456789'), eq(customPresets={}),
            eq(customPresets=[{**PRESET, 'gains': [20] * 10}]),
            {'extra_settings': {'normalization': {'targetLufs': 'loud'}}},
        ):
            data = definition({'theme': 'green', **edit})
            multipart = backup_format.pack(data, backup._section_limits(), backup.MAX_PART_BYTES, backup.MAX_PARTS)
            for payload in (data, multipart):
                for query in ('?dry_run=1', ''):
                    with self.subTest(edit=edit, version=payload['schema_version'], query=query):
                        response = self.client.post(RESTORE + query, payload, format='json')
                        self.assertEqual(response.status_code, 400, response.content)
                        self.assertIn(next(iter(edit)), response.json()['error'])
                        self.assertFalse(Channel.objects.filter(owner=self.owner).exists())
                        self.assertEqual(UserConfig.objects.get(user=self.owner).updated_at, config.updated_at)

    def test_legacy_row_allows_independent_repair_without_rewriting_other_fields(self):
        bad = {**EXTRAS, 'equalizer': {'customPresets': {}}}
        config = UserConfig.objects.create(user=self.owner, volume=125, extra_settings=bad)
        self.assertEqual(self.client.get(CONFIG).status_code, 200)
        self.assertEqual(UserConfig.objects.get(pk=config.pk).updated_at, config.updated_at)
        self.assertEqual(self.client.post(CONFIG, {'volume': 70}, format='json').status_code, 200)
        config.refresh_from_db()
        self.assertEqual((config.volume, config.extra_settings), (70, bad))
        response = self.client.post(CONFIG, {'extra_settings': EXTRAS}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['config']['volume'], 70)
