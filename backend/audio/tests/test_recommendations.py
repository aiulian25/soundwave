from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from audio.models import Audio
from audio.views_recommendations import AudioRecommendationsView
from user.models import Account


class RecommendationMixTests(TestCase):
    def setUp(self):
        self.owner = Account.objects.create_user('listener', 'listener@example.test')
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.seed = self.track('seed', 'original')
        self.track('foreign', 'other', owner=Account.objects.create_user('other', 'other@example.test'),
                   is_favorite=True, play_count=500)

    def track(self, key, channel, **fields):
        return Audio.objects.create(
            youtube_id=key, owner=fields.pop('owner', self.owner), channel_id=channel, channel_name=channel,
            title=fields.pop('title', 'Evening'), duration=100, file_path=key, file_size=1,
            published_date=timezone.now(), **fields,
        )

    def ids(self):
        result = self.client.get('/api/audio/seed/recommendations/').json()
        self.assertEqual(result['total'], len(result['recommendations']))
        self.assertEqual(sum(result['algorithm_weights'].values()), 100)
        return [row['youtube_id'] for row in result['recommendations']]

    def test_secondary_candidates_and_overlapping_favorite(self):
        for i in range(6):
            self.track(f'same{i}', 'original', play_count=100, is_favorite=True)
        for i in range(3):
            self.track(f'title{i}', 'artist', play_count=10)
        self.track('duration', 'third', title='Different')
        self.track('favorite', 'fourth', is_favorite=True, play_count=2)
        view = AudioRecommendationsView()
        for group in (view.get_similar_content_recommendations, view.get_similar_duration_tracks,
                      view.get_contextual_favorite_tracks):
            self.assertTrue(all(row.channel_id != 'original' and row.owner_id == self.owner.pk
                                for row in group(self.owner, self.seed)))
        ids = self.ids()
        self.assertEqual(len(set(ids)), 10)
        self.assertTrue(all(key.startswith('same') for key in ids[:5]))
        self.assertCountEqual(ids[5:8], ['title0', 'title1', 'title2'])
        self.assertEqual(ids[8:], ['duration', 'favorite'])

    def test_small_library_never_repeats_or_crosses_owners(self):
        self.assertEqual(self.ids(), [])
        self.track('only', 'original')
        self.assertEqual(self.ids(), ['only'])
