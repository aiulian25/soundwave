"""SW-023: the final progress of a play must survive delayed reports and cleanup."""
import time
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from unittest import skipUnless
from uuid import uuid4

from django.db import connection, transaction
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient

from audio.models import Audio, AudioProgress
from user.models import Account

PROGRESS = '/api/audio/song/progress/'
FINISHED = {'position': 120, 'completed': True}


class ProgressFixtures:
    def setUp(self):
        super().setUp()
        self.owner = Account.objects.create_user('listener', 'listener@test.invalid')
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.writer = str(uuid4())
        self.track = Audio.objects.create(
            owner=self.owner, youtube_id='song', title='Song', channel_id='UC', channel_name='Channel',
            duration=120, file_path='song.m4a', file_size=1, published_date=timezone.now(),
        )

    def report(self, play, sequence, position, completed=False):
        return {
            'writer_id': self.writer, 'play_number': play, 'sequence': sequence,
            'position': position, 'completed': completed,
        }

    def save(self, body):
        response = self.client.post(PROGRESS, body, format='json')
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def resumable_positions(self):
        response = self.client.get('/api/stats/homepage/')
        self.assertEqual(response.status_code, 200, response.content)
        return [item['position'] for item in response.json()['continue_listening']]


class ProgressTests(ProgressFixtures, TestCase):
    def test_completion_survives_delayed_pause_and_later_cleanup(self):
        self.assertEqual(self.save(self.report(1, 3, 120, True)), FINISHED)
        saved = AudioProgress.objects.get()
        for report in (self.report(1, 2, 64), self.report(1, 4, 120)):
            with self.subTest(report=report):
                self.assertEqual(self.save(report), FINISHED)
                current = AudioProgress.objects.get()
                self.assertEqual((current.position, current.completed, current.last_updated),
                                 (120, True, saved.last_updated))
                self.assertEqual(self.resumable_positions(), [])

    def test_seek_backwards_wins_over_older_and_duplicate_reports(self):
        self.save(self.report(1, 1, 90))
        expected = {'position': 23, 'completed': False}
        self.assertEqual(self.save(self.report(1, 3, 23)), expected)
        self.assertEqual(self.save(self.report(1, 2, 102)), expected)
        self.assertEqual(self.save(self.report(1, 3, 97)), expected)
        self.assertEqual(self.resumable_positions(), [23])

    def test_replay_can_pause_and_an_old_completion_cannot_hide_it(self):
        self.save(self.report(4, 9, 120, True))
        self.assertEqual(self.resumable_positions(), [])
        replay = {'position': 18, 'completed': False}
        self.assertEqual(self.save(self.report(5, 1, 18)), replay)
        self.assertEqual(self.save(self.report(4, 10, 120, True)), replay)
        self.assertEqual(self.resumable_positions(), [18])

    def test_new_writer_can_start_from_its_own_first_play(self):
        self.save(self.report(4, 9, 120, True))
        self.writer = str(uuid4())
        self.assertEqual(self.save(self.report(1, 1, 31)), {'position': 31, 'completed': False})
        self.assertEqual(self.resumable_positions(), [31])

    def test_legacy_reports_keep_arrival_order(self):
        self.save(self.report(4, 9, 120, True))
        self.assertEqual(self.save({'position': 29}), {'position': 29, 'completed': False})
        self.assertEqual(self.resumable_positions(), [29])
        self.assertEqual(self.save(FINISHED), FINISHED)
        self.assertEqual(self.resumable_positions(), [])

    def test_invalid_or_partial_ordering_cannot_change_progress(self):
        self.save(self.report(1, 1, 35))
        order = {'writer_id': self.writer, 'play_number': 2, 'sequence': 1}
        partial = [{k: v for k, v in order.items() if k != missing} for missing in order]
        for fields in [*partial, {'writer_id': self.writer}, {**order, 'writer_id': 'wrong'},
                       {**order, 'play_number': 0}, {**order, 'sequence': 0}]:
            with self.subTest(fields=fields):
                response = self.client.post(PROGRESS, {**FINISHED, **fields}, format='json')
                self.assertEqual(response.status_code, 400)
        self.assertEqual(self.resumable_positions(), [35])


@skipUnless(connection.vendor == 'postgresql', 'Requires concurrent PostgreSQL transactions')
class ConcurrentProgressTests(ProgressFixtures, TransactionTestCase):
    def test_delayed_pause_waiting_on_completion_cannot_overwrite_it(self):
        self.save(self.report(1, 1, 20))
        pids = Queue()

        def pause():
            client = APIClient()
            client.force_authenticate(self.owner)
            try:
                with connection.cursor() as cursor:
                    cursor.execute('SELECT pg_backend_pid()')
                    pids.put(cursor.fetchone()[0])
                return client.post(PROGRESS, self.report(1, 2, 58), format='json')
            finally:
                connection.close()

        with ThreadPoolExecutor(1) as pool:
            with transaction.atomic(), connection.cursor() as cursor:
                # The worker can still see the initial position until completion commits.
                self.assertEqual(self.save(self.report(1, 3, 120, True)), FINISHED)
                pending = pool.submit(pause)
                worker = pids.get(timeout=5)
                deadline = time.monotonic() + 5
                while True:
                    cursor.execute('SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))', [worker])
                    if cursor.fetchone()[0]:
                        break
                    if pending.done() or time.monotonic() >= deadline:
                        self.fail('Pause did not overlap the uncommitted completion')
                    time.sleep(0.01)
            response = pending.result(timeout=5)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), FINISHED)
        self.assertEqual(self.resumable_positions(), [])
