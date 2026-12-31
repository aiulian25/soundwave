"""The `seen` flag on an achievement is for API clients: only the API changes it, per account."""

from django.test import TestCase
from rest_framework.test import APIClient

from stats.models import Achievement
from user.models import Account

ACHIEVEMENTS_URL = '/api/stats/achievements/'
UNSEEN_ONLY = {'unseen': 'true'}


class AchievementSeenFlagTests(TestCase):
    def setUp(self):
        self.owner = Account.objects.create_user('badge_owner', 'badge_owner@test.local', 'Ownerpw_2026!')
        self.other = Account.objects.create_user('badge_other', 'badge_other@test.local', 'Otherpw_2026!')
        self.first = Achievement.objects.create(user=self.owner, achievement_type='tracks_10')
        self.second = Achievement.objects.create(user=self.owner, achievement_type='tracks_50')
        self.foreign = Achievement.objects.create(user=self.other, achievement_type='tracks_10')
        self.client = APIClient()
        self.client.force_authenticate(user=self.owner)

    def unseen_ids(self):
        return {row['id'] for row in self.client.get(ACHIEVEMENTS_URL, UNSEEN_ONLY).json()}

    def test_an_unlocked_achievement_starts_unseen_and_reading_the_list_does_not_mark_it(self):
        self.client.get(ACHIEVEMENTS_URL)
        self.client.get(ACHIEVEMENTS_URL, {'progress': 'true'})

        self.assertEqual(self.unseen_ids(), {self.first.id, self.second.id})

    def test_marking_chosen_achievements_leaves_the_rest_unseen_and_the_full_list_unchanged(self):
        answer = self.client.patch(ACHIEVEMENTS_URL, {'ids': [self.first.id]}, format='json')

        self.assertEqual(answer.json(), {'marked_seen': 1})
        self.assertEqual(self.unseen_ids(), {self.second.id})
        self.assertEqual(len(self.client.get(ACHIEVEMENTS_URL).json()), 2)

    def test_marking_all_covers_only_the_caller_s_achievements(self):
        answer = self.client.patch(ACHIEVEMENTS_URL, {'all': True}, format='json')

        self.assertEqual(answer.json(), {'marked_seen': 2})
        self.assertEqual(self.unseen_ids(), set())
        self.assertFalse(Achievement.objects.get(pk=self.foreign.pk).seen)

    def test_another_account_s_achievement_cannot_be_marked(self):
        answer = self.client.patch(ACHIEVEMENTS_URL, {'ids': [self.foreign.id]}, format='json')

        self.assertEqual(answer.json(), {'marked_seen': 0})
        self.assertFalse(Achievement.objects.get(pk=self.foreign.pk).seen)

    def test_invalid_choices_change_nothing(self):
        for body in (
            [], {'ids': [], 'all': False}, {}, {'all': False}, {'all': 'false', 'ids': [self.first.id]}, {'all': 'true'},
            {'all': 1}, {'all': None}, {'all': True, 'ids': []}, {'all': True, 'ids': [self.first.id]},
            {'ids': str(self.first.id)}, {'ids': self.first.id}, {'ids': None}, {'ids': {}},
            *({'ids': [self.first.id, bad]} for bad in ('2', True, 1.5, 0, -1, None, [], {}, 2**63)),
        ):
            with self.subTest(body=body):
                answer = self.client.patch(ACHIEVEMENTS_URL, body, format='json')
                self.assertEqual(answer.status_code, 400)
                self.assertTrue(answer.json())
                self.assertFalse(Achievement.objects.filter(seen=True).exists())

    def test_selected_ids_do_not_affect_other_owners(self):
        body = {'ids': [self.first.id, self.foreign.id]}
        answer = self.client.patch(ACHIEVEMENTS_URL, body, format='json')
        self.assertEqual(answer.json(), {'marked_seen': 1})
        self.assertEqual(list(Achievement.objects.filter(seen=True).values_list('pk', flat=True)), [self.first.pk])

    def test_empty_list_is_an_explicit_no_op(self):
        answer = self.client.patch(ACHIEVEMENTS_URL, {'ids': []}, format='json')
        self.assertEqual(answer.json(), {'marked_seen': 0})
        self.assertFalse(Achievement.objects.filter(seen=True).exists())
