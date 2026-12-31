"""Views for splitting a long mix into segments and listing them (F3).

Source precedence for the split: F2's captured `Audio.chapters` when they give at least two
usable parts, otherwise the tracklist parsed from `Audio.description`. Parts are persisted as
AudioSegment rows. The player reads the same accepted parts from Audio.chapters.
"""

import logging
import math

from django.db import transaction
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers, status
from rest_framework.response import Response

from audio.models import Audio
from audio.models_segments import AudioSegment
from audio.serializers_segments import AudioSegmentSerializer
from audio.serializers import AudioSerializer
from audio.tracklist_parser import parse_tracklist
from common.views import ApiBaseView

logger = logging.getLogger(__name__)

# What the two views answer, for the generated API description. Checked against the real
# answers in common/tests/test_api_schema.py.
SPLIT_RESULT = inline_serializer('SplitResult', {
    'count': serializers.IntegerField(),
    'segments': AudioSegmentSerializer(many=True),
    'audio': AudioSerializer(),
})
SPLIT_REFUSAL = inline_serializer('SplitRefusal', {
    'error': serializers.CharField(),
    'code': serializers.CharField(),
})
SEGMENT_LIST = inline_serializer('SegmentList', {'segments': AudioSegmentSerializer(many=True)})


def _offset(value):
    """A chapter time in seconds, or None unless it is a finite, non-negative number."""
    is_number = isinstance(value, (int, float)) and not isinstance(value, bool)
    if not is_number or not math.isfinite(value) or value < 0:
        return None
    return float(value)


def _segments_from_chapters(chapters, duration):
    """Normalize F2 chapter dicts into ordered, non-overlapping [{title,start,end}] inside the track.

    A chapter without a usable start is dropped. Each part ends at its own end, the next part's
    start or the track's end, whichever comes first; a missing or unusable end is derived from
    the other two. Of chapters sharing a start, the last listed keeps it.
    """
    try:
        total = int(duration)
    except (TypeError, ValueError):
        total = 0

    timed_chapters = []
    for chapter in chapters or []:
        start = _offset(chapter.get('start')) if isinstance(chapter, dict) else None
        if start is None or (total and start >= total):
            continue
        timed_chapters.append((start, chapter))
    timed_chapters.sort(key=lambda timed: timed[0])

    track_end = float(total) if total else None
    parts = []
    for index, (start, chapter) in enumerate(timed_chapters):
        next_start = timed_chapters[index + 1][0] if index + 1 < len(timed_chapters) else None
        bounds = [bound for bound in (next_start, track_end) if bound is not None]
        declared_end = _offset(chapter.get('end'))
        end = min(bounds if declared_end is None else [declared_end, *bounds], default=start)
        if end <= start:
            continue
        parts.append({**chapter, 'title': chapter.get('title', '') or '', 'start': start, 'end': end})
    return parts


class AudioSplitView(ApiBaseView):
    """POST: split a mix into segments from its chapters/description tracklist."""

    @extend_schema(request=None, responses={201: SPLIT_RESULT, 400: SPLIT_REFUSAL})
    @transaction.atomic
    def post(self, request, youtube_id):
        audio = get_object_or_404(Audio.objects.select_for_update(), youtube_id=youtube_id, owner=request.user)

        # Prefer F2 chapters; fall back to parsing the stored description.
        parts = _segments_from_chapters(audio.chapters, audio.duration)
        if len(parts) < 2:
            parts = parse_tracklist(audio.description, audio.duration)

        if len(parts) < 2:
            return Response(
                {'error': 'No tracklist found in chapters or description.', 'code': 'no_tracklist'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # The parent lock serializes even the first split, when there are no child rows to lock.
        if audio.chapters != parts:
            audio.chapters = parts
            audio.save(update_fields=['chapters'])

        AudioSegment.objects.filter(audio=audio).delete()
        AudioSegment.objects.bulk_create([
            AudioSegment(
                audio=audio,
                title=p['title'],
                start_seconds=p['start'],
                end_seconds=p['end'],
                order=i,
            )
            for i, p in enumerate(parts)
        ])

        segments = AudioSegment.objects.filter(audio=audio)
        return Response(
            {
                'count': segments.count(),
                'segments': AudioSegmentSerializer(segments, many=True).data,
                'audio': AudioSerializer(audio).data,
            },
            status=status.HTTP_201_CREATED,
        )


class AudioSegmentsView(ApiBaseView):
    """GET: list the segments previously created for a mix."""

    @extend_schema(responses={200: SEGMENT_LIST})
    def get(self, request, youtube_id):
        audio = get_object_or_404(Audio, youtube_id=youtube_id, owner=request.user)
        segments = AudioSegment.objects.filter(audio=audio)
        return Response({'segments': AudioSegmentSerializer(segments, many=True).data})
