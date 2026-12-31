"""Celery tasks for automatic lyrics fetching"""
from hashlib import sha256
from inspect import signature
import json

from celery import Task, shared_task
from django.conf import settings
from django.utils import timezone
from audio.lyrics_service import fetch_outcome
from datetime import timedelta
import logging

logger = logging.getLogger(__name__)

AUTOMATIC_LYRICS_OFF = 'Automatic lyrics fetching is turned off (AUTO_FETCH_LYRICS)'


def _count_result(results, lyrics):
    outcome = fetch_outcome(lyrics)
    results['success' if outcome in ('hit', 'instrumental') else 'failed'] += 1
    if outcome != 'hit':
        results[outcome] = results.get(outcome, 0) + 1


def _owned_audio(audio_id, owner_id):
    """The track only if it still exists under this active owner; a job never outlives either."""
    from audio.models import Audio

    return Audio.objects.select_related('lyrics').filter(
        pk=audio_id, owner_id=owner_id, owner__is_active=True,
    ).first()


def prepare_lyrics_batch(tracks):
    """Reserve missing rows at selection so a later deletion cancels that work."""
    from audio.models_lyrics import Lyrics

    selected = list(tracks.values_list('pk', 'youtube_id', 'lyrics__pk'))
    Lyrics.objects.bulk_create(
        [Lyrics(audio_id=pk) for pk, _, existing in selected if existing is None],
        ignore_conflicts=True,
    )
    return [(pk, video) for pk, video, _ in selected]


def _replacement_version(lyrics):
    # Keep private lyrics out of the message.
    from audio.lyrics_service import lyrics_snapshot

    return sha256(json.dumps(lyrics_snapshot(lyrics), default=str).encode()).hexdigest()


class _SingleLyricsTask(Task):
    def apply_async(self, args=None, kwargs=None, **options):
        """Bind an explicit queued replacement to what the caller could replace."""
        params = signature(self.run).bind(*(args or ()), **(kwargs or {})).arguments
        if params.get('force'):
            from audio.lyrics_service import prepare_lyrics_fetch

            lyrics = prepare_lyrics_fetch(params['audio_id'], params['owner_id'])
            if lyrics is not None:
                headers = dict(options.get('headers') or {})
                headers.setdefault('lyrics_version', _replacement_version(lyrics))
                options['headers'] = headers
        return super().apply_async(args, kwargs, **options)


# The names changed with the signatures: a queued job carrying only a YouTube ID is left
# unregistered and dropped by the worker, never run under its old global lookup.
@shared_task(bind=True, base=_SingleLyricsTask, name="audio.fetch_lyrics_for_owned_audio")
def fetch_lyrics_for_audio(self, audio_id: int, owner_id: int, force: bool = False):
    """
    Fetch lyrics for a single audio track
    
    Args:
        audio_id: Primary key of the audio
        owner_id: Account the request was authorized for
        force: Replace existing lyrics only if they have not changed since the request
    """
    from audio.lyrics_service import LyricsService
    
    audio = _owned_audio(audio_id, owner_id)
    if audio is None:
        logger.info(f"Skipped lyrics fetch: audio {audio_id} is gone or its owner is inactive")
        return {"status": "skipped", "audio_id": audio_id}
    
    selected = getattr(audio, 'lyrics', None)
    if not self.request.called_directly:
        # Legacy deliveries have no replacement version. They can still fill an
        # existing empty row, but cannot revive a deletion or replace an edit.
        version = (self.request.headers or {}).get('lyrics_version')
        if selected is None or (force and version != _replacement_version(selected)):
            return {"status": "skipped", "audio_id": audio_id}

    try:
        lyrics = LyricsService().fetch_and_store_lyrics(audio, force=force, selected=selected)
        if lyrics is None:
            return {"status": "skipped", "audio_id": audio_id}
        outcome = fetch_outcome(lyrics)
        status = 'success' if outcome in ('hit', 'instrumental') else outcome
        return {'status': status, 'audio_id': audio_id, 'outcome': outcome}
    except Exception as e:
        logger.error(f"Error fetching lyrics for audio {audio_id}: {e}")
        return {"status": "error", "error": str(e)}


@shared_task(bind=True, name="audio.fetch_lyrics_batch_for_owner")
def fetch_lyrics_batch(self, audio_ids: list, owner_id: int, delay_seconds: int = 2):
    """
    Fetch lyrics for multiple audio tracks with delay between requests
    
    Args:
        audio_ids: Primary keys of the audio
        owner_id: Account the request was authorized for
        delay_seconds: Delay between requests to avoid rate limiting
    """
    import time
    from audio.lyrics_service import LyricsService
    from audio.models import Audio

    # Direct callers have no earlier dispatch. Queued callers prepared these rows
    # before sending the IDs, so a deleted selection must stay absent.
    if self.request.called_directly:
        prepare_lyrics_batch(Audio.objects.filter(pk__in=audio_ids, owner_id=owner_id, owner__is_active=True))
    
    service = LyricsService()
    results = {
        'success': 0,
        'failed': 0,
        'skipped': 0,
    }
    
    for audio_id in audio_ids:
        audio = _owned_audio(audio_id, owner_id)
        if audio is None or not hasattr(audio, 'lyrics'):
            results['skipped'] += 1
            continue
        
        try:
            lyrics = service.fetch_and_store_lyrics(audio, selected=audio.lyrics)
            if lyrics is None:
                results['skipped'] += 1
            else:
                _count_result(results, lyrics)
        except Exception as e:
            results['failed'] += 1
            logger.error(f"Error fetching lyrics for audio {audio_id}: {e}")
        
        # Delay to avoid rate limiting
        if delay_seconds > 0:
            time.sleep(delay_seconds)
    
    return results


def _audio_missing_lyrics(max_attempts):
    """Active owners' downloaded tracks that still have no lyrics worth keeping."""
    from audio.models import Audio
    
    # file_path indicates downloaded
    return Audio.objects.filter(owner__is_active=True).exclude(
        file_path=''
    ).exclude(
        file_path__isnull=True
    ).exclude(
        lyrics__fetch_attempted=True,
        lyrics__fetch_attempts__gte=max_attempts
    ).exclude(
        lyrics__synced_lyrics__gt=''
    ).exclude(
        lyrics__plain_lyrics__gt=''
    ).exclude(
        lyrics__is_instrumental=True
    ).select_related('lyrics')


def _fetch_missing_lyrics(audio_without_lyrics):
    import time
    from audio.lyrics_service import LyricsService
    from audio.models_lyrics import Lyrics
    
    if not audio_without_lyrics:
        logger.info("No audio tracks need lyrics fetching")
        return {"status": "no_work", "message": "No tracks need lyrics"}
    
    # Reserve even the untried tracks before the first provider call. Someone
    # may upload and delete a later track's lyrics while the batch is running.
    missing = {audio.pk: Lyrics(audio_id=audio.pk) for audio in audio_without_lyrics if not hasattr(audio, 'lyrics')}
    Lyrics.objects.bulk_create(list(missing.values()), ignore_conflicts=True)

    service = LyricsService()
    results = {
        'processed': 0,
        'success': 0,
        'failed': 0,
    }
    
    for audio in audio_without_lyrics:
        try:
            selected = missing.get(audio.pk) or audio.lyrics
            lyrics = service.fetch_and_store_lyrics(audio, selected=selected)
            if lyrics is None:
                continue
            results['processed'] += 1
            
            _count_result(results, lyrics)
                
        except Exception as e:
            logger.error(f"Error in auto-fetch for {audio.title}: {e}")
            results['failed'] += 1
        
        # Small delay to be nice to the API
        time.sleep(1)
    
    logger.info(f"Auto-fetch completed: {results}")
    return results


@shared_task(name="audio.auto_fetch_lyrics")
def auto_fetch_lyrics(limit: int = 50, max_attempts: int = 3):
    """
    Scheduled, instance-wide fetch for audio without lyrics; never dispatched by a request
    
    Args:
        limit: Maximum number of tracks to process
        max_attempts: Skip tracks that have been attempted this many times
    """
    if not settings.AUTO_FETCH_LYRICS:
        return AUTOMATIC_LYRICS_OFF
    return _fetch_missing_lyrics(_audio_missing_lyrics(max_attempts)[:limit])


@shared_task(name="audio.fetch_missing_lyrics_for_owner")
def fetch_missing_lyrics_for_owner(owner_id: int, limit: int = 50, max_attempts: int = 3):
    """
    Fetch lyrics for one account's audio without lyrics
    
    Args:
        owner_id: Account the request was authorized for
        limit: Maximum number of tracks to process
        max_attempts: Skip tracks that have been attempted this many times
    """
    return _fetch_missing_lyrics(_audio_missing_lyrics(max_attempts).filter(owner_id=owner_id)[:limit])


@shared_task(name="audio.cleanup_lyrics_cache")
def cleanup_lyrics_cache(days_old: int = 30):
    """
    Clean up old lyrics cache entries
    
    Args:
        days_old: Remove cache entries older than this many days
    """
    from audio.models_lyrics import LyricsCache
    from django.utils import timezone
    from datetime import timedelta
    
    cutoff_date = timezone.now() - timedelta(days=days_old)
    
    # Delete old not_found entries
    deleted_count = LyricsCache.objects.filter(
        not_found=True,
        cached_date__lt=cutoff_date
    ).delete()[0]
    
    # Delete old unused entries (not accessed in the last N days)
    deleted_unused = LyricsCache.objects.filter(
        last_accessed__lt=cutoff_date,
        access_count=0
    ).delete()[0]
    
    logger.info(f"Cleaned up {deleted_count} not_found and {deleted_unused} unused cache entries")
    
    return {
        'deleted_not_found': deleted_count,
        'deleted_unused': deleted_unused,
    }


@shared_task(name="audio.refetch_failed_lyrics")
def refetch_failed_lyrics(days_old: int = 7, limit: int = 20):
    """
    Retry fetching lyrics for tracks that failed before
    
    Args:
        days_old: Retry tracks that failed more than this many days ago
        limit: Maximum number of tracks to retry
    """
    from audio.models_lyrics import Lyrics
    from audio.lyrics_service import LyricsService
    from django.utils import timezone
    from datetime import timedelta
    
    if not settings.AUTO_FETCH_LYRICS:
        return AUTOMATIC_LYRICS_OFF
    
    cutoff_date = timezone.now() - timedelta(days=days_old)
    
    # Find tracks that failed but haven't been tried recently
    failed_lyrics = Lyrics.objects.filter(
        audio__owner__is_active=True,
        fetch_attempted=True,
        synced_lyrics='',
        plain_lyrics='',
        is_instrumental=False,
        fetched_date__lt=cutoff_date,
        fetch_attempts__lt=5  # Don't retry if attempted 5+ times
    ).select_related('audio')[:limit]
    
    service = LyricsService()
    results = {
        'retried': 0,
        'success': 0,
        'failed': 0,
    }
    
    for lyrics in failed_lyrics:
        try:
            updated = service.fetch_and_store_lyrics(lyrics.audio, selected=lyrics, retry_failed=True)
            if updated is None:
                continue
            results['retried'] += 1
            
            _count_result(results, updated)
                
        except Exception as e:
            logger.error(f"Error retrying lyrics for {lyrics.audio.title}: {e}")
            results['failed'] += 1
        
        import time
        time.sleep(2)  # Be nice to the API
    
    logger.info(f"Refetch completed: {results}")
    return results
