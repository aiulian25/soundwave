"""F16 — sonic-similarity radio / Auto-DJ.

The pure similarity/energy math is tested directly, the acceptance criteria use hand-set
feature_vectors, and the extract task's guard branches return before the lazy librosa import.
RealExtractionTests alone runs librosa, on a generated file.

Run: python manage.py test audio.tests.test_radio_features --settings=config.settings_test
"""
import shutil
import subprocess
import tempfile
from datetime import timedelta
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from unittest import skipUnless

from django.test import TestCase, SimpleTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from user.models import Account
from audio.models import Audio
from audio.models_radio import RadioTrackFeedback
from audio import radio_features as rf


class PureMathTests(SimpleTestCase):
    def test_feature_distance_is_magnitude_sensitive(self):
        self.assertEqual(rf.feature_distance([0.5, 0.5], [0.5, 0.5]), 0.0)
        # scalar multiples are NOT zero distance (unlike cosine) -> magnitude counts
        self.assertGreater(rf.feature_distance([0.1, 0.2], [0.5, 1.0]), 0.0)
        self.assertEqual(rf.feature_distance([], [1, 2]), float('inf'))

    def test_clip01_clamps(self):
        self.assertEqual(rf._clip01(-5), 0.0)
        self.assertEqual(rf._clip01(2), 1.0)
        self.assertEqual(rf._clip01(0.5), 0.5)
        self.assertEqual(rf._clip01(None), 0.0)

    def test_build_feature_vector_normalized(self):
        vector = rf.build_feature_vector(0.8, 128, 4000, 0.1, 5000, 9)
        self.assertEqual(len(vector), rf.FEATURE_VECTOR_DIM)
        self.assertTrue(all(0.0 <= value <= 1.0 for value in vector))
        garbage = rf.build_feature_vector(None, None, None, None, None, None)
        self.assertTrue(all(0.0 <= value <= 1.0 for value in garbage))

    def test_winddown_target_strictly_decreasing(self):
        targets = [rf.energy_target(rf.CURVE_WINDDOWN, p) for p in (0.0, 0.25, 0.5, 0.75, 1.0)]
        for current, nxt in zip(targets, targets[1:]):
            self.assertLess(nxt, current)

    def test_focus_and_party_stay_in_range(self):
        for curve in (rf.CURVE_FOCUS, rf.CURVE_PARTY):
            for p in (0.0, 0.5, 1.0):
                target = rf.energy_target(curve, p)
                self.assertTrue(0.0 <= target <= 1.0)


class SonicAcceptanceTests(SimpleTestCase):
    """Acceptance: sonic's first 5 picks are nearer to the seed than artist-mode picks."""

    @staticmethod
    def _track(vector, channel_id='ch'):
        return SimpleNamespace(feature_vector=vector, channel_id=channel_id, genre='', youtube_id='x')

    def test_sonic_first5_mean_distance_below_artist(self):
        seed = [0.5, 0.5, 0.5, 0.5, 0.5, 0.5]
        # Acoustically near, DIFFERENT artists (slightly-off directions -> tiny cosine distance).
        near = [self._track([0.5, 0.5, 0.5, 0.5, 0.5, 0.5 + 0.03 * i], channel_id=f'other{i}') for i in range(6)]
        # Artist-mode picks: SAME channel as seed but far-off vectors.
        far = [self._track([0.95, 0.05, 0.95, 0.05, 0.95, 0.05], channel_id='SEEDCH') for _ in range(6)]

        ranked = rf.rank_by_sonic_distance(seed, near + far, seed_channel_id='SEEDCH')
        sonic_first5 = ranked[:5]
        sonic_mean = sum(rf.feature_distance(seed, t.feature_vector) for t in sonic_first5) / 5
        artist_mean = sum(rf.feature_distance(seed, t.feature_vector) for t in far[:5]) / 5
        self.assertLess(sonic_mean, artist_mean)


class AutoDjWindDownTests(SimpleTestCase):
    def test_winddown_chosen_energies_monotonically_non_increasing(self):
        pool = [SimpleNamespace(energy=round(0.05 * i, 3), youtube_id=f't{i}') for i in range(1, 21)]  # 0.05..1.0
        remaining = list(pool)
        chosen_energies = []
        for position in range(10):
            progress = min(position / rf.AUTODJ_SESSION_LENGTH, 1.0)
            target = rf.energy_target(rf.CURVE_WINDDOWN, progress)
            chosen = rf.nearest_by_energy(target, remaining)[0]
            chosen_energies.append(chosen.energy)
            remaining.remove(chosen)
        for current, nxt in zip(chosen_energies, chosen_energies[1:]):
            self.assertLessEqual(nxt, current)


class HighSkipExclusionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.alice = Account.objects.create_user('alice_sk', 'alice_sk@test.local', 'Alicepw_2026!')
        cls.bob = Account.objects.create_user('bob_sk', 'bob_sk@test.local', 'Bobpw_2026!')

    def test_high_skip_is_owner_scoped(self):
        for _ in range(3):
            RadioTrackFeedback.objects.create(user=self.alice, youtube_id='SKIP1', channel_id='c', feedback_type='skipped')
        RadioTrackFeedback.objects.create(user=self.bob, youtube_id='SKIP1', channel_id='c', feedback_type='skipped')
        self.assertIn('SKIP1', rf.high_skip_youtube_ids(self.alice))
        self.assertNotIn('SKIP1', rf.high_skip_youtube_ids(self.bob))  # bob skipped only once

    def test_high_skip_ignores_feedback_outside_the_retention_window(self):
        """Keeps the per-next-track aggregate O(recent history), not O(lifetime)."""
        for _ in range(3):
            RadioTrackFeedback.objects.create(
                user=self.alice, youtube_id='OLDSKIP', channel_id='c', feedback_type='skipped'
            )
        self.assertIn('OLDSKIP', rf.high_skip_youtube_ids(self.alice))

        # created_at is auto_now_add, so backdate via queryset.update (bypasses auto fields).
        stale = timezone.now() - timedelta(days=rf.RADIO_FEEDBACK_RETENTION_DAYS + 1)
        RadioTrackFeedback.objects.filter(youtube_id='OLDSKIP').update(created_at=stale)
        self.assertNotIn('OLDSKIP', rf.high_skip_youtube_ids(self.alice))


class RadioModeViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = Account.objects.create_user('radio_u', 'radio_u@test.local', 'Radiopw_2026!')

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def _audio(self, youtube_id, vector, energy, channel='ch'):
        return Audio.objects.create(
            owner=self.user, youtube_id=youtube_id, title=youtube_id, channel_id=channel,
            channel_name='C', duration=100, file_path=f'C/{youtube_id}.m4a', file_size=1,
            published_date=timezone.now(), feature_vector=vector, energy=energy,
        )

    def test_mix_openers_choose_marked_and_underplayed_tracks(self):
        marked = self._audio('marked', [], 0.5)
        popular = self._audio('popular', [], 0.5)
        rare = self._audio('rare', [], 0.5)
        Audio.objects.filter(pk=marked.pk).update(is_favorite=True)
        Audio.objects.filter(pk=popular.pk).update(play_count=100)
        Audio.objects.filter(pk=rare.pk).update(play_count=2)
        for mode, expected in [('favorites', marked), ('discovery', rare)]:
            result = self.client.post('/api/radio/start/', {'mode': mode}, format='json')
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json()['first_track']['youtube_id'], expected.youtube_id)
            # Leave only the twice-played track eligible for Discovery.
            Audio.objects.filter(pk=marked.pk).update(play_count=3)

    def test_sonic_radio_returns_owner_scoped_neighbor(self):
        self._audio('SEED', [0.5, 0.5, 0.5, 0.5, 0.5, 0.5], 0.5)
        self._audio('NEAR', [0.5, 0.5, 0.5, 0.5, 0.5, 0.55], 0.5, channel='other')
        self._audio('FAR', [0.95, 0.05, 0.95, 0.05, 0.95, 0.05], 0.9, channel='other2')
        start = self.client.post('/api/radio/start/', {'mode': 'sonic', 'seed_youtube_id': 'SEED'}, format='json')
        self.assertEqual(start.status_code, 200)
        nxt = self.client.get('/api/radio/next/')
        self.assertEqual(nxt.status_code, 200)
        self.assertIn(nxt.json()['track']['youtube_id'], {'NEAR', 'FAR'})  # never the seed, owner-scoped

    def test_autodj_radio_returns_track(self):
        for index, energy in enumerate([0.2, 0.5, 0.9]):
            self._audio(f'A{index}', [energy] * 6, energy, channel=f'ch{index}')
        start = self.client.post('/api/radio/start/', {'mode': 'autodj', 'curve': 'winddown'}, format='json')
        self.assertEqual(start.status_code, 200)
        nxt = self.client.get('/api/radio/next/')
        self.assertEqual(nxt.status_code, 200)
        self.assertIn(nxt.json()['track']['youtube_id'], {'A0', 'A1', 'A2'})


class ExtractFeaturesGuardTests(TestCase):
    """The task's guard branches return before importing librosa, proving a librosa-free load."""

    @classmethod
    def setUpTestData(cls):
        cls.user = Account.objects.create_user('feat_u', 'feat_u@test.local', 'Featpw_2026!')

    def test_nonexistent_audio_returns_guard(self):
        from task.tasks import extract_features_task
        self.assertIn('no longer exists', extract_features_task(999999))

    def test_missing_file_path_returns_guard(self):
        from task.tasks import extract_features_task
        audio = Audio.objects.create(
            owner=self.user, youtube_id='NOFILE', title='x', channel_id='c', channel_name='C',
            duration=1, file_path='', file_size=0, published_date=timezone.now(),
        )
        self.assertIn('has no file', extract_features_task(audio.id))


@skipUnless(find_spec('librosa') and shutil.which('ffmpeg'), 'needs the sonic analysis stack')
class RealExtractionTests(TestCase):
    """Inside the production image this also proves librosa can run on its read-only filesystem."""

    SAMPLE_SECONDS = 5

    def test_a_generated_file_gets_a_feature_vector(self):
        from task.tasks import extract_features_task

        media_root = tempfile.TemporaryDirectory()
        self.addCleanup(media_root.cleanup)
        subprocess.run(
            ['ffmpeg', '-y', '-loglevel', 'error', '-f', 'lavfi',
             '-i', f'anoisesrc=d={self.SAMPLE_SECONDS}:c=pink:r=22050:a=0.3',
             str(Path(media_root.name) / 'noise.wav')],
            check=True,
        )
        user = Account.objects.create_user('real_feat_u', 'real_feat@test.local', 'Featpw_2026!')
        audio = Audio.objects.create(
            owner=user, youtube_id='REALFILE', title='x', channel_id='c', channel_name='C',
            duration=self.SAMPLE_SECONDS, file_path='noise.wav', file_size=1, published_date=timezone.now(),
        )

        with override_settings(MEDIA_ROOT=media_root.name):
            outcome = extract_features_task(audio.id)

        audio.refresh_from_db()
        self.assertIn('Extracted features', outcome)
        self.assertTrue(audio.feature_vector)


class TitleSimilarityBoundTests(TestCase):
    """The title heuristic ORs `title ILIKE '%kw%'` terms, which no B-tree index can serve,
    so the number of terms is a performance guard worth pinning."""

    def _helper(self):
        from audio.views_radio import RadioNextTrackView
        return RadioNextTrackView()._find_similar_by_title_string

    def test_or_fan_out_is_capped(self):
        from audio.views_radio import TITLE_KEYWORD_LIMIT

        many_keywords = 'alpha bravo charlie delta echo foxtrot'
        sql = str(self._helper()(many_keywords, Audio.objects.all()).query)
        self.assertEqual(sql.count('LIKE'), TITLE_KEYWORD_LIMIT)

    def test_result_stays_composable_and_meta_ordered(self):
        """An in-helper slice would break `.filter()` on the result and drop the
        index-backed Meta ordering, so the helper must return an unsliced queryset."""
        qs = self._helper()('alpha bravo', Audio.objects.all())
        self.assertIn('published_date', str(qs.query))          # (owner, -published_date) index
        qs.filter(duration__gt=1)                               # raises if already sliced

    def test_stop_words_and_short_words_are_ignored(self):
        """A title of only stop/short words yields no keywords, so no candidates.

        Asserted on results rather than SQL: the helper returns `.none()`, whose query has
        no SQL at all and raises EmptyResultSet if stringified.
        """
        owner = Account.objects.create_user('tsb_u', 'tsb@test.local', 'Tsbpw_2026!')
        Audio.objects.create(
            owner=owner, youtube_id='TSB1', title='Official Video Alpha', channel_id='c',
            channel_name='C', duration=100, file_path='C/TSB1.m4a', file_size=1,
            published_date=timezone.now(),
        )
        library = Audio.objects.filter(owner=owner)

        self.assertEqual(self._helper()('the a of official video hd', library).count(), 0)
        # ...but a real keyword still matches, so the filter is not vacuously empty.
        self.assertEqual(self._helper()('alpha', library).count(), 1)
