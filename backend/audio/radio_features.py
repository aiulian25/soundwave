"""Pure sonic-similarity + Auto-DJ math for radio (F16).

Deliberately free of librosa/numpy so this module (and its tests) load in the base image
without the heavy DSP stack — only extract_features_task imports librosa, lazily. Everything
here operates on plain lists / model instances, so the similarity and energy-curve logic is
fully unit-testable without any audio files.
"""

import math
import random

# --- feature-vector normalization constants -----------------------------------------------
FEATURE_VECTOR_DIM = 7
_ENERGY_RMS_CEILING = 0.3        # RMS ~0.3 treated as "loud" -> maps to 1.0
_TEMPO_MAX_BPM = 200.0
_CENTROID_MAX_HZ = 8000.0
_ROLLOFF_MAX_HZ = 11025.0        # ~Nyquist/2 at sr=22050
_PITCH_CLASSES = 12

KEY_NAMES = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B']

# --- Auto-DJ energy curves ----------------------------------------------------------------
CURVE_FOCUS = 'focus'
CURVE_PARTY = 'party'
CURVE_WINDDOWN = 'winddown'
ENERGY_CURVES = (CURVE_FOCUS, CURVE_PARTY, CURVE_WINDDOWN)
DEFAULT_CURVE = CURVE_FOCUS

# How many positions the curve spans before it plateaus at its terminal target.
AUTODJ_SESSION_LENGTH = 25

# Bound the in-memory candidate scan so a huge library can't create an unbounded distance pass.
CANDIDATE_POOL_LIMIT = 400
HIGH_SKIP_THRESHOLD = 3
# Retention window for RadioTrackFeedback. The aggregate below and the weekly prune task
# (task.tasks.prune_radio_feedback_task) MUST share it: a lookback wider than the retention
# would silently query rows that have already been deleted.
RADIO_FEEDBACK_RETENTION_DAYS = 90


def _num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _clip01(value):
    number = _num(value)
    if number < 0.0:
        return 0.0
    if number > 1.0:
        return 1.0
    return number


def energy_from_rms(rms):
    """Map a raw RMS reading to a normalized 0..1 energy."""
    return _clip01(_num(rms) / _ENERGY_RMS_CEILING)


def build_feature_vector(energy, bpm, spectral_centroid_hz, zcr, rolloff_hz, key_index):
    """Map raw DSP scalars to a normalized 7-dim vector in [0,1] (no librosa).

    Musical key is encoded CYCLICALLY (sin/cos of the pitch class) across two dimensions so
    adjacent/enharmonic keys are near and the C<->B wrap is respected — a linear key index
    would wrongly place C and B maximally apart.
    """
    key_angle = 2.0 * math.pi * (_num(key_index) % _PITCH_CLASSES) / _PITCH_CLASSES
    return [
        _clip01(energy),
        _clip01(_num(bpm) / _TEMPO_MAX_BPM),
        _clip01(_num(spectral_centroid_hz) / _CENTROID_MAX_HZ),
        _clip01(zcr),
        _clip01(_num(rolloff_hz) / _ROLLOFF_MAX_HZ),
        (math.sin(key_angle) + 1.0) / 2.0,
        (math.cos(key_angle) + 1.0) / 2.0,
    ]


def feature_distance(a, b):
    """Euclidean (L2) distance over [0,1]-boxed feature vectors — the metric used for sonic
    ranking. Preferred over cosine here: the features are already per-dimension normalized, so
    magnitude differences (a loud/fast track vs a quiet/slow one) must count, and cosine is
    magnitude-invariant. Returns +inf on degenerate/mismatched input so such tracks rank last.
    """
    if not a or not b or len(a) != len(b):
        return float('inf')
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))


def rank_by_sonic_distance(seed_vector, tracks, seed_channel_id=None, seed_genre=''):
    """Return tracks (with a feature_vector) sorted nearest-first by Euclidean feature distance
    to the seed, breaking ties toward the same artist/genre."""
    scored = []
    for track in tracks:
        vector = getattr(track, 'feature_vector', None)
        if not vector:
            continue
        distance = feature_distance(seed_vector, vector)
        same_artist_or_genre = bool(
            (seed_channel_id and getattr(track, 'channel_id', '') == seed_channel_id)
            or (seed_genre and getattr(track, 'genre', '') == seed_genre)
        )
        scored.append((distance, 0 if same_artist_or_genre else 1, track))
    scored.sort(key=lambda item: (item[0], item[1]))
    return [track for _distance, _tie, track in scored]


def energy_target(curve, progress):
    """Target energy 0..1 for a position `progress` (0..1) along an Auto-DJ curve.

    winddown is strictly decreasing (0.9 -> 0.1); party builds to a sustained peak; focus
    warms up to a steady moderate level.
    """
    p = 0.0 if progress < 0.0 else 1.0 if progress > 1.0 else progress
    if curve == CURVE_WINDDOWN:
        return max(0.9 - 0.8 * p, 0.1)
    if curve == CURVE_PARTY:
        return min(0.4 + 1.5 * p, 1.0)
    # focus (default): gentle warm-up to a stable ~0.6
    return 0.45 + 0.15 * min(p / 0.2, 1.0)


def nearest_by_energy(target, tracks):
    """Return tracks (with an energy value) sorted by |energy - target| ascending."""
    scored = []
    for track in tracks:
        energy = getattr(track, 'energy', None)
        if energy is None:
            continue
        scored.append((abs(_num(energy) - target), track))
    scored.sort(key=lambda item: item[0])
    return [track for _distance, track in scored]


# A set of up to this many rows is sampled from all of its keys. Above it, matches are dense
# enough in key order that reading CANDIDATE_POOL_LIMIT of them skips few other rows.
EVENLY_SAMPLED_SET_LIMIT = 5000


def _candidate_keys(queryset):
    """The primary keys of `queryset` to pick among.

    A set of up to EVENLY_SAMPLED_SET_LIMIT rows gives all its keys, read in whatever order
    its filter's index provides. A larger one gives CANDIDATE_POOL_LIMIT keys, read in key
    order from a random starting point and wrapping round to the lowest key.
    """
    from django.db.models import Max, Min

    keys = queryset.order_by().values_list('pk', flat=True)
    first_keys = list(keys[:EVENLY_SAMPLED_SET_LIMIT + 1])
    if len(first_keys) <= EVENLY_SAMPLED_SET_LIMIT:
        return first_keys

    bounds = queryset.aggregate(lowest=Min('pk'), highest=Max('pk'))
    starting_key = random.randint(bounds['lowest'], bounds['highest'])
    keys_in_order = keys.order_by('pk')
    pool = list(keys_in_order.filter(pk__gte=starting_key)[:CANDIDATE_POOL_LIMIT])
    if len(pool) < CANDIDATE_POOL_LIMIT:
        pool += keys_in_order.filter(pk__lt=starting_key)[:CANDIDATE_POOL_LIMIT - len(pool)]
    return pool


def random_sample(queryset, count):
    """Up to `count` different rows of `queryset`, picked at random without ordering all of it.

    The picks are made among a bounded pool of candidate keys. A set of up to
    EVENLY_SAMPLED_SET_LIMIT rows is sampled evenly. A larger one slightly favours rows that
    follow gaps in the keys, which is a fair price for not ranking the whole library on
    every request.
    """
    pool = _candidate_keys(queryset)
    picked_keys = random.sample(pool, min(count, len(pool)))
    picked = list(queryset.model._default_manager.filter(pk__in=picked_keys))
    random.shuffle(picked)
    return picked


def random_row(queryset):
    """One row of `queryset` picked at random, or None when it is empty."""
    return next(iter(random_sample(queryset, 1)), None)


def high_skip_youtube_ids(user, min_skips=HIGH_SKIP_THRESHOLD):
    """youtube_ids this user has skipped at least `min_skips` times (durable, owner-scoped)."""
    from datetime import timedelta
    from django.db.models import Count
    from django.utils import timezone
    from audio.models_radio import RadioTrackFeedback

    # Bounded by the retention window so this stays O(recent history) instead of growing
    # with the user's entire listening lifetime -- it runs on every Auto-DJ next-track.
    # Index-supported by RadioTrackFeedback's ('user', '-created_at') composite.
    cutoff = timezone.now() - timedelta(days=RADIO_FEEDBACK_RETENTION_DAYS)
    rows = (
        RadioTrackFeedback.objects
        .filter(user=user, feedback_type='skipped', created_at__gte=cutoff)
        .values('youtube_id')
        .annotate(skip_count=Count('id'))
        .filter(skip_count__gte=min_skips)
    )
    return {row['youtube_id'] for row in rows}
