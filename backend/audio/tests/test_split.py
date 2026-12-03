"""Tests for the mix auto-split feature (F3): tracklist parser + /split/ + /segments/."""

from unittest import mock

from django.db import DatabaseError
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from user.models import Account
from audio.models import Audio
from audio.models_segments import AudioSegment
from audio.tracklist_parser import parse_tracklist
from audio.views_segments import _segments_from_chapters


def _make_audio(owner, youtube_id, title, description='', duration=600, chapters=None):
    return Audio.objects.create(
        owner=owner, youtube_id=youtube_id, title=title,
        description=description, channel_id='UC_test', channel_name='Test Channel',
        duration=duration, file_path=f'Test Channel/{title}.m4a', file_size=1024,
        published_date=timezone.now(), chapters=chapters or [],
    )


class TracklistParserTests(TestCase):
    def test_basic_tracklist(self):
        segs = parse_tracklist('0:00 A\n3:20 B\n7:10 C', 600)
        self.assertEqual(segs, [
            {'title': 'A', 'start': 0, 'end': 200},
            {'title': 'B', 'start': 200, 'end': 430},
            {'title': 'C', 'start': 430, 'end': 600},
        ])

    def test_no_tracklist_returns_empty(self):
        self.assertEqual(parse_tracklist('just a description, no times', 600), [])
        self.assertEqual(parse_tracklist('', 600), [])
        self.assertEqual(parse_tracklist('0:00 only one line', 600), [])  # < 2 -> empty

    def test_hms_and_separators(self):
        segs = parse_tracklist('0:00 - Intro\n1:07:10 Artist - Closer', 4100)
        self.assertEqual(len(segs), 2)
        self.assertEqual(segs[1]['start'], 4030)
        self.assertEqual(segs[1]['title'], 'Artist - Closer')


class TimestampBoundaryTests(TestCase):
    """AUD-01: a timestamp that is not a real time is not a segment boundary."""

    def test_seconds_past_59_are_not_timestamps(self):
        segs = parse_tracklist('0:00 A\n0:99 Not a time\n0:60 Nor this\n3:00 C', 600)

        self.assertEqual(segs, [
            {'title': 'A', 'start': 0, 'end': 180},
            {'title': 'C', 'start': 180, 'end': 600},
        ])

    def test_minutes_past_59_after_hours_are_not_timestamps(self):
        segs = parse_tracklist('0:00 A\n1:75:00 Not a time\n1:10:00 C', 9000)

        self.assertEqual([(seg['title'], seg['start'], seg['end']) for seg in segs], [('A', 0, 4200), ('C', 4200, 9000)])

    def test_long_mixes_may_count_minutes_past_59(self):
        segs = parse_tracklist('0:00 A\n75:30 B', 5000)

        self.assertEqual(segs[1], {'title': 'B', 'start': 4530, 'end': 5000})

    def test_only_one_real_timestamp_is_no_tracklist(self):
        self.assertEqual(parse_tracklist('0:00 A\n0:75 Not a time', 600), [])

    def test_lines_out_of_order_or_past_the_end_still_give_ordered_parts_inside_the_track(self):
        segs = parse_tracklist('5:00 C\n0:00 A\n2:00 B\n20:00 Past the end', 600)

        self.assertEqual([(seg['title'], seg['start'], seg['end']) for seg in segs],
                         [('A', 0, 120), ('B', 120, 300), ('C', 300, 600)])

    def test_a_repeated_timestamp_gives_one_part_and_the_same_one_every_time(self):
        segs = parse_tracklist('0:00 A\n2:00 First listed\n2:00 Last listed\n4:00 D', 600)

        self.assertEqual([(seg['title'], seg['start'], seg['end']) for seg in segs],
                         [('A', 0, 120), ('Last listed', 120, 240), ('D', 240, 600)])


class ChapterBoundaryTests(TestCase):
    """AUD-01: only finite, non-negative times inside the track become parts."""

    def _boundaries(self, chapters, duration=100):
        return [(part['title'], part['start'], part['end']) for part in _segments_from_chapters(chapters, duration)]

    def test_unusable_starts_are_dropped(self):
        unusable = [-10, float('nan'), float('inf'), float('-inf'), True, '5', None]
        for start in unusable:
            with self.subTest(start=start):
                chapters = [{'title': 'bad', 'start': start, 'end': 5},
                            {'title': 'a', 'start': 5, 'end': 10}, {'title': 'b', 'start': 10, 'end': 20}]

                self.assertEqual(self._boundaries(chapters), [('a', 5.0, 10.0), ('b', 10.0, 20.0)])

    def test_an_unusable_end_is_taken_from_the_next_start(self):
        for end in (float('nan'), float('inf'), -3, None, 'later'):
            with self.subTest(end=end):
                chapters = [{'title': 'a', 'start': 0, 'end': end}, {'title': 'b', 'start': 30}]

                self.assertEqual(self._boundaries(chapters), [('a', 0.0, 30.0), ('b', 30.0, 100.0)])

    def test_parts_never_overlap(self):
        chapters = [{'title': 'a', 'start': 0, 'end': 50}, {'title': 'b', 'start': 30, 'end': 60}]

        self.assertEqual(self._boundaries(chapters), [('a', 0.0, 30.0), ('b', 30.0, 60.0)])

    def test_parts_stay_inside_the_track(self):
        chapters = [{'title': 'a', 'start': 0, 'end': 80}, {'title': 'b', 'start': 80, 'end': 150},
                    {'title': 'after the end', 'start': 100, 'end': 120}]

        self.assertEqual(self._boundaries(chapters), [('a', 0.0, 80.0), ('b', 80.0, 100.0)])

    def test_a_repeated_start_gives_one_part_and_the_same_one_every_time(self):
        chapters = [{'title': 'first listed', 'start': 10, 'end': 40}, {'title': 'last listed', 'start': 10, 'end': 40},
                    {'title': 'c', 'start': 40, 'end': 60}]

        self.assertEqual(self._boundaries(chapters), [('last listed', 10.0, 40.0), ('c', 40.0, 60.0)])

    def test_well_formed_chapters_are_unchanged(self):
        chapters = [{'title': 'a', 'start': 0, 'end': 40.5}, {'title': 'b', 'start': 40.5, 'end': 100}]

        self.assertEqual(self._boundaries(chapters), [('a', 0.0, 40.5), ('b', 40.5, 100.0)])


class SplitEndpointTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.alice = Account.objects.create_user('alice', 'alice@test.local', 'Alicepw_2026!')
        cls.bob = Account.objects.create_user('bob', 'bob@test.local', 'Bobpw_2026!')
        cls.mix = _make_audio(cls.alice, 'MIX_YT_ID0', 'Big Mix',
                              description='0:00 A\n3:20 B\n7:10 C', duration=600)
        cls.plain = _make_audio(cls.alice, 'PLAIN_YT_ID', 'No Tracklist',
                               description='Thanks for watching!', duration=600)

    def client_for(self, user):
        c = APIClient(); c.force_authenticate(user=user); return c

    def test_split_creates_segments(self):
        resp = self.client_for(self.alice).post(f'/api/audio/{self.mix.youtube_id}/split/')
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data['count'], 3)
        segs = list(AudioSegment.objects.filter(audio=self.mix).order_by('order'))
        self.assertEqual([s.start_seconds for s in segs], [0, 200, 430])
        self.assertEqual([s.end_seconds for s in segs], [200, 430, 600])
        # Item 2 starts at 200 and ends (auto-advances) at 430 — the acceptance case.
        self.assertEqual((segs[1].start_seconds, segs[1].end_seconds), (200, 430))

    def test_split_is_idempotent(self):
        c = self.client_for(self.alice)
        c.post(f'/api/audio/{self.mix.youtube_id}/split/')
        c.post(f'/api/audio/{self.mix.youtube_id}/split/')
        self.assertEqual(AudioSegment.objects.filter(audio=self.mix).count(), 3)

    def test_no_tracklist_is_friendly_400_not_500(self):
        resp = self.client_for(self.alice).post(f'/api/audio/{self.plain.youtube_id}/split/')
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.data.get('code'), 'no_tracklist')

    def test_bob_cannot_split_alice_mix(self):
        resp = self.client_for(self.bob).post(f'/api/audio/{self.mix.youtube_id}/split/')
        self.assertEqual(resp.status_code, 404)
        self.assertFalse(AudioSegment.objects.filter(audio=self.mix).exists())

    def test_segments_listing_owner_scoped(self):
        self.client_for(self.alice).post(f'/api/audio/{self.mix.youtube_id}/split/')
        ok = self.client_for(self.alice).get(f'/api/audio/{self.mix.youtube_id}/segments/')
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(len(ok.data['segments']), 3)
        denied = self.client_for(self.bob).get(f'/api/audio/{self.mix.youtube_id}/segments/')
        self.assertEqual(denied.status_code, 404)


    def test_unusable_chapter_times_never_become_stored_parts(self):
        mix = _make_audio(self.alice, 'BAD_CHAPTERS', 'Odd Chapters', duration=300, chapters=[
            {'title': 'negative', 'start': -10, 'end': 5},
            {'title': 'a', 'start': 0, 'end': 120},
            {'title': 'b', 'start': 120, 'end': 400},
            {'title': 'after the end', 'start': 500, 'end': 600},
        ])

        resp = self.client_for(self.alice).post(f'/api/audio/{mix.youtube_id}/split/')

        self.assertEqual(resp.status_code, 201, resp.data)
        stored = [(s.title, s.start_seconds, s.end_seconds) for s in AudioSegment.objects.filter(audio=mix)]
        self.assertEqual(stored, [('a', 0, 120), ('b', 120, 300)])

    def test_a_failed_replacement_keeps_the_previous_split(self):
        client = self.client_for(self.alice)
        client.post(f'/api/audio/{self.mix.youtube_id}/split/')
        before = list(AudioSegment.objects.filter(audio=self.mix).values_list('title', 'start_seconds', 'end_seconds'))
        chapters_before = Audio.objects.get(pk=self.mix.pk).chapters
        client.raise_request_exception = False

        with mock.patch.object(AudioSegment.objects, 'bulk_create', side_effect=DatabaseError('synthetic')):
            resp = client.post(f'/api/audio/{self.mix.youtube_id}/split/')

        self.assertEqual(resp.status_code, 500)
        after = list(AudioSegment.objects.filter(audio=self.mix).values_list('title', 'start_seconds', 'end_seconds'))
        self.assertEqual(after, before)
        self.assertEqual(len(after), 3)
        self.assertEqual(Audio.objects.get(pk=self.mix.pk).chapters, chapters_before)
