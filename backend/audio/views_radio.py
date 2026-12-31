"""Smart Radio / Auto-DJ API views"""

from django.db import transaction
from django.db.models import Count, Q, F
from django.db.models.functions import Abs
from django.utils import timezone
from rest_framework.response import Response
from rest_framework import status
from common.views import ApiBaseView
from audio.models import Audio
from audio.models_radio import RadioSession, RadioTrackFeedback
from audio.serializers import AudioSerializer
from audio.serializers_radio import (
    RadioSessionSerializer,
    RadioSettingsSerializer,
    StartRadioSerializer,
    RadioLikeSerializer,
    RadioSkipSerializer,
    SKIPPED_FEEDBACK,
)
from audio.radio_features import (
    rank_by_sonic_distance,
    energy_target,
    nearest_by_energy,
    high_skip_youtube_ids,
    random_row,
    random_sample,
    CANDIDATE_POOL_LIMIT,
    AUTODJ_SESSION_LENGTH,
    DEFAULT_CURVE,
)
import random
import re

# Title-similarity heuristic: each keyword adds another `title ILIKE '%kw%'` term to an
# OR that no B-tree index can serve, so every extra keyword multiplies the scan cost while
# adding little relevance. Three is the point of diminishing returns.
TITLE_KEYWORD_LIMIT = 3


class RadioStartView(ApiBaseView):
    """Start a new radio session"""
    
    def post(self, request):
        serializer = StartRadioSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {'error': 'Invalid data', 'details': serializer.errors},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        data = serializer.validated_data
        mode = data['mode']
        variety_level = data.get('variety_level', 50)
        curve = data.get('curve') or ''

        # Get seed track/channel info
        seed_youtube_id = data.get('seed_youtube_id', '')
        seed_channel_id = data.get('seed_channel_id', '')
        seed_title = ''
        seed_artist = ''
        
        # Validate seed track exists
        if mode in ('track', 'sonic') and seed_youtube_id:
            try:
                seed_audio = Audio.objects.get(youtube_id=seed_youtube_id, owner=request.user)
                seed_title = seed_audio.title
                seed_artist = seed_audio.artist or seed_audio.channel_name
                seed_channel_id = seed_audio.channel_id
            except Audio.DoesNotExist:
                return Response(
                    {'error': 'Seed track not found'},
                    status=status.HTTP_404_NOT_FOUND
                )
        
        # For artist mode, get channel info
        if mode == 'artist' and seed_channel_id:
            channel_audio = Audio.objects.filter(
                channel_id=seed_channel_id, owner=request.user
            ).first()
            if channel_audio:
                seed_artist = channel_audio.artist or channel_audio.channel_name
                seed_title = f"Radio based on {seed_artist}"
        
        # For favorites/discovery/recent modes
        if mode == 'favorites':
            seed_title = "Favorites Mix"
            seed_artist = "Your favorite tracks"
        elif mode == 'discovery':
            seed_title = "Discovery Radio"
            seed_artist = "Explore your library"
        elif mode == 'recent':
            seed_title = "Recently Added"
            seed_artist = "Your newest tracks"
        elif mode == 'autodj':
            seed_title = "Auto-DJ"
            seed_artist = "Energy-sequenced session"

        # Install the actual opening pick and its counters in one write. A seed
        # supplied for an artist or mix need not be the track that was selected.
        if mode in ('track', 'sonic') and seed_youtube_id:
            first_track = seed_audio
        else:
            first_track = self._get_first_track_for_mode(request.user, mode, seed_channel_id, curve)

        session, _ = RadioSession.objects.update_or_create(
            user=request.user,
            defaults={
                'mode': mode,
                'seed_youtube_id': seed_youtube_id,
                'seed_channel_id': seed_channel_id,
                'seed_title': seed_title[:RadioSession._meta.get_field('seed_title').max_length],
                'seed_artist': seed_artist[:RadioSession._meta.get_field('seed_artist').max_length],
                'is_active': True,
                'current_youtube_id': first_track.youtube_id if first_track else '',
                'played_youtube_ids': [first_track.youtube_id] if first_track else [],
                'skipped_youtube_ids': [],
                'selection_count': 1 if first_track else 0,
                'skip_count': 0,
                'variety_level': variety_level,
                'energy_curve': curve,
            }
        )
        
        session_data = RadioSessionSerializer(session).data

        # Sonic ranking needs the seed's acoustic feature vector. Without it the mode
        # degrades to metadata similarity, so say so instead of silently playing something
        # the user did not ask for.
        features_ready = True
        if mode == 'sonic' and seed_youtube_id:
            features_ready = bool(seed_audio.feature_vector)

        return Response({
            'message': 'Radio started',
            'session': session_data,
            'first_track': AudioSerializer(first_track).data if first_track else None,
            'features_ready': features_ready,
        })
    
    def _get_first_track_for_mode(self, user, mode, seed_channel_id=None, curve=''):
        """Get the first track for non-track modes"""
        if mode == 'artist' and seed_channel_id:
            return Audio.objects.filter(
                owner=user, channel_id=seed_channel_id
            ).order_by('-play_count').first()
        elif mode == 'favorites':
            return random_row(Audio.objects.filter(owner=user, is_favorite=True))
        elif mode == 'discovery':
            return random_row(Audio.objects.filter(owner=user, play_count__lt=3))
        elif mode == 'recent':
            return Audio.objects.filter(
                owner=user
            ).order_by('-downloaded_date').first()
        elif mode == 'autodj':
            # Same skip filter the next-track path applies: opening a session with a track the
            # user has repeatedly skipped contradicts the rest of the curve.
            skip_ids = high_skip_youtube_ids(user)
            pool = [
                track
                for track in Audio.objects.filter(owner=user).exclude(energy__isnull=True)[:CANDIDATE_POOL_LIMIT]
                if track.youtube_id not in skip_ids
            ]
            if pool:
                target = energy_target(curve or DEFAULT_CURVE, 0.0)
                ranked = nearest_by_energy(target, pool)
                if ranked:
                    return ranked[0]
        return None


class RadioStopView(ApiBaseView):
    """Stop the current radio session"""

    @transaction.atomic
    def post(self, request):
        try:
            session = RadioSession.objects.select_for_update().get(user=request.user)
            session.is_active = False
            session.save(update_fields=['is_active', 'updated_at'])
            
            return Response({
                'message': 'Radio stopped',
                'tracks_played': session.selection_count,
                'tracks_skipped': session.skip_count,
            })
        except RadioSession.DoesNotExist:
            return Response({
                'message': 'No active radio session',
            })


class RadioStatusView(ApiBaseView):
    """Get current radio session status"""
    
    def get(self, request):
        try:
            session = RadioSession.objects.get(user=request.user)
            
            # Get current track details
            current_track = None
            if session.current_youtube_id:
                try:
                    audio = Audio.objects.get(
                        youtube_id=session.current_youtube_id,
                        owner=request.user
                    )
                    current_track = AudioSerializer(audio).data
                except Audio.DoesNotExist:
                    pass
            
            return Response({
                'has_session': True,
                'session': RadioSessionSerializer(session).data,
                'current_track': current_track,
            })
        except RadioSession.DoesNotExist:
            return Response({
                'has_session': False,
                'session': None,
                'current_track': None,
            })


class RadioNextTrackView(ApiBaseView):
    """Get the next track for the radio"""
    
    def get(self, request):
        # The session stays locked from the pick until it is recorded, so simultaneous requests
        # take turns and each one excludes the track the one before it chose.
        with transaction.atomic():
            try:
                session = RadioSession.objects.select_for_update().get(user=request.user, is_active=True)
            except RadioSession.DoesNotExist:
                return Response(
                    {'error': 'No active radio session'},
                    status=status.HTTP_404_NOT_FOUND
                )

            # Get next track based on mode and learning
            next_track, reason = self._get_next_track(request.user, session)

            if not next_track:
                return Response(
                    {'error': 'No more tracks available', 'suggestion': 'Download more music or reset radio'},
                    status=status.HTTP_404_NOT_FOUND
                )

            # Update session
            session.add_to_history(next_track.youtube_id, was_skipped=False)

        return Response({
            'track': AudioSerializer(next_track).data,
            'queue_position': session.selection_count,
            'total_played': session.selection_count,
            'radio_mode': session.mode,
            'seed_title': session.seed_title,
            'reason': reason,
        })
    
    def _get_next_track(self, user, session):
        """Smart track selection based on mode, history, and learning"""
        excluded_ids = session.get_excluded_ids()
        variety = session.variety_level / 100.0  # 0.0 to 1.0
        
        # Get base queryset excluding already played/skipped
        base_qs = Audio.objects.filter(owner=user).exclude(
            youtube_id__in=excluded_ids
        )
        
        # Apply channel preferences (boost liked, reduce disliked)
        if session.disliked_channels:
            # Reduce chance of disliked channels but don't fully exclude
            if random.random() > 0.2:  # 80% chance to exclude disliked channels
                base_qs = base_qs.exclude(channel_id__in=session.disliked_channels)
        
        candidates = []
        reasons = []
        
        if session.mode == 'track':
            candidates, reasons = self._get_track_mode_candidates(user, session, base_qs, variety)
        elif session.mode == 'artist':
            candidates, reasons = self._get_artist_mode_candidates(user, session, base_qs, variety)
        elif session.mode == 'favorites':
            candidates, reasons = self._get_favorites_mode_candidates(user, session, base_qs, variety)
        elif session.mode == 'discovery':
            candidates, reasons = self._get_discovery_mode_candidates(user, session, base_qs, variety)
        elif session.mode == 'recent':
            candidates, reasons = self._get_recent_mode_candidates(user, session, base_qs, variety)
        elif session.mode == 'sonic':
            candidates, reasons = self._get_sonic_mode_candidates(user, session, base_qs, variety)
        elif session.mode == 'autodj':
            candidates, reasons = self._get_autodj_mode_candidates(user, session, base_qs, variety)
        
        # If we have candidates, pick one with weighted randomness
        if candidates:
            # Boost liked channels
            weighted_candidates = []
            weighted_reasons = []
            for track, reason in zip(candidates, reasons):
                weight = 1
                if track.channel_id in session.liked_channels:
                    weight = 2  # Double chance for liked channels
                if track.is_favorite:
                    weight += 1  # Bonus for favorites
                for _ in range(weight):
                    weighted_candidates.append(track)
                    weighted_reasons.append(reason)
            
            if weighted_candidates:
                idx = random.randrange(len(weighted_candidates))
                return weighted_candidates[idx], weighted_reasons[idx]
        
        # Fallback: any track from library
        fallback = random_row(base_qs)
        return fallback, "Random from library" if fallback else None
    
    def _get_sonic_mode_candidates(self, user, session, base_qs, variety):
        """Acoustically similar tracks: nearest by Euclidean (L2) distance over feature_vector (F16)."""
        candidates = []
        reasons = []

        seed_audio = None
        if session.seed_youtube_id:
            try:
                seed_audio = Audio.objects.get(youtube_id=session.seed_youtube_id, owner=user)
            except Audio.DoesNotExist:
                pass

        # No acoustic seed yet (features not extracted/backfilled): degrade to the metadata
        # heuristics rather than falling through to the random fallback, which plays
        # unrelated genres under a "Sonic" label.
        if not seed_audio or not seed_audio.feature_vector:
            return self._get_track_mode_candidates(user, session, base_qs, variety)

        # Narrow the pool to the tracks closest in energy FIRST (DB-side), so a library larger
        # than the cap is not sliced arbitrarily by publish date before the in-memory ranking.
        seed_energy = seed_audio.energy if seed_audio.energy is not None else 0.5
        pool = list(
            base_qs.exclude(feature_vector=[])
            .exclude(energy__isnull=True)
            .annotate(_energy_delta=Abs(F('energy') - seed_energy))
            .order_by('_energy_delta')[:CANDIDATE_POOL_LIMIT]
        )
        ranked = rank_by_sonic_distance(
            seed_audio.feature_vector,
            pool,
            seed_channel_id=seed_audio.channel_id,
            seed_genre=seed_audio.genre,
        )
        # Nothing in the library carries a comparable vector yet -> same degradation.
        if not ranked:
            return self._get_track_mode_candidates(user, session, base_qs, variety)

        # Keep the near-neighbour window tight so the weighted pick stays acoustically close.
        window = 3 + int(variety * 4)
        for track in ranked[:window]:
            candidates.append(track)
            reasons.append("Sonically similar")
        return candidates, reasons

    def _get_autodj_mode_candidates(self, user, session, base_qs, variety):
        """Sequence along an energy curve: pick tracks nearest this position's target energy (F16)."""
        candidates = []
        reasons = []

        curve = session.energy_curve or DEFAULT_CURVE
        # The opening pick used position zero. Each prior pick advances the curve once.
        position = session.selection_count
        progress = min(position / AUTODJ_SESSION_LENGTH, 1.0) if AUTODJ_SESSION_LENGTH else 1.0
        target = energy_target(curve, progress)

        skip_ids = high_skip_youtube_ids(user)
        # Order by closeness to the target energy DB-side so the cap keeps the relevant tracks.
        pool = [
            track
            for track in base_qs.exclude(energy__isnull=True)
            .annotate(_energy_delta=Abs(F('energy') - target))
            .order_by('_energy_delta')[:CANDIDATE_POOL_LIMIT]
            if track.youtube_id not in skip_ids
        ]
        ranked = nearest_by_energy(target, pool)
        window = 2 + int(variety * 4)
        for track in ranked[:window]:
            candidates.append(track)
            reasons.append(f"Auto-DJ ({curve}): energy ~{target:.2f}")
        return candidates, reasons

    def _get_track_mode_candidates(self, user, session, base_qs, variety):
        """Get candidates for track-based radio"""
        candidates = []
        reasons = []
        
        # Get seed track for reference
        seed_audio = None
        if session.seed_youtube_id:
            try:
                seed_audio = Audio.objects.get(youtube_id=session.seed_youtube_id, owner=user)
            except Audio.DoesNotExist:
                pass
        
        # 1. Same channel/artist (high priority when variety is low)
        if seed_audio and random.random() > variety * 0.7:
            same_channel = base_qs.filter(channel_id=seed_audio.channel_id).order_by('-play_count')[:5]
            for track in same_channel:
                candidates.append(track)
                reasons.append(f"Same artist: {track.channel_name}")
        
        # 2. Similar content (keywords from title)
        if seed_audio:
            similar = self._find_similar_by_title(seed_audio, base_qs)[:5]
            for track in similar:
                candidates.append(track)
                reasons.append("Similar content")
        
        # 3. Similar duration
        if seed_audio:
            duration = seed_audio.duration
            similar_duration = base_qs.filter(
                duration__gte=int(duration * 0.7),
                duration__lte=int(duration * 1.3)
            ).order_by('-play_count')[:3]
            for track in similar_duration:
                candidates.append(track)
                reasons.append("Similar length")
        
        # 4. From liked channels
        if session.liked_channels:
            liked_tracks = random_sample(base_qs.filter(channel_id__in=session.liked_channels), 3)
            for track in liked_tracks:
                candidates.append(track)
                reasons.append("From a channel you like")
        
        # 5. Add some variety/randomness based on variety level
        if variety > 0.3:
            random_count = int(variety * 5)
            random_tracks = random_sample(base_qs, random_count)
            for track in random_tracks:
                candidates.append(track)
                reasons.append("Discover something new")
        
        return candidates, reasons
    
    def _get_artist_mode_candidates(self, user, session, base_qs, variety):
        """Get candidates for artist-based radio"""
        candidates = []
        reasons = []
        
        # Primary: tracks from the seed artist/channel
        if session.seed_channel_id:
            artist_tracks = base_qs.filter(channel_id=session.seed_channel_id).order_by('-play_count')
            for track in artist_tracks[:8]:
                candidates.append(track)
                reasons.append(f"By {session.seed_artist}")
        
        # Add variety from similar artists (based on title keywords)
        if variety > 0.2 and session.seed_channel_id:
            # Get typical titles from this artist to find similar content
            artist_titles = Audio.objects.filter(
                owner=user, channel_id=session.seed_channel_id
            ).values_list('title', flat=True)[:5]
            
            for title in artist_titles:
                similar = self._find_similar_by_title_string(title, base_qs.exclude(channel_id=session.seed_channel_id))[:2]
                for track in similar:
                    candidates.append(track)
                    reasons.append("Similar style")
        
        return candidates, reasons
    
    def _get_favorites_mode_candidates(self, user, session, base_qs, variety):
        """Get candidates for favorites mix"""
        candidates = []
        reasons = []
        
        # Primary: favorite tracks
        favorites = random_sample(base_qs.filter(is_favorite=True), 8)
        for track in favorites:
            candidates.append(track)
            reasons.append("One of your favorites")
        
        # Add some non-favorites for discovery
        if variety > 0.3:
            non_favorites = base_qs.filter(is_favorite=False).order_by('-play_count')[:3]
            for track in non_favorites:
                candidates.append(track)
                reasons.append("Popular in your library")
        
        return candidates, reasons
    
    def _get_discovery_mode_candidates(self, user, session, base_qs, variety):
        """Get candidates for discovery mode - find underplayed tracks"""
        candidates = []
        reasons = []
        
        # Primary: rarely played tracks
        rarely_played = random_sample(base_qs.filter(play_count__lt=3), 6)
        for track in rarely_played:
            candidates.append(track)
            reasons.append("Rediscover this track")
        
        # Never played
        never_played = random_sample(base_qs.filter(play_count=0), 4)
        for track in never_played:
            candidates.append(track)
            reasons.append("You haven't played this yet")
        
        # Mix in some favorites to keep it enjoyable
        favorites = random_sample(base_qs.filter(is_favorite=True), 2)
        for track in favorites:
            candidates.append(track)
            reasons.append("A favorite to keep things fresh")
        
        return candidates, reasons
    
    def _get_recent_mode_candidates(self, user, session, base_qs, variety):
        """Get candidates for recently added mode"""
        candidates = []
        reasons = []
        
        # Primary: recently downloaded
        recent = base_qs.order_by('-downloaded_date')
        for track in recent[:8]:
            candidates.append(track)
            reasons.append("Recently added")
        
        # Mix in some older favorites
        if variety > 0.4:
            favorites = random_sample(base_qs.filter(is_favorite=True), 2)
            for track in favorites:
                candidates.append(track)
                reasons.append("An old favorite")
        
        return candidates, reasons
    
    def _find_similar_by_title(self, seed_audio, queryset):
        """Find tracks with similar title keywords"""
        return self._find_similar_by_title_string(seed_audio.title, queryset)
    
    def _find_similar_by_title_string(self, title, queryset):
        """Find tracks with similar title keywords from a string"""
        # Extract keywords
        title_words = re.sub(r'[^\w\s]', '', title.lower()).split()
        stop_words = {
            'the', 'a', 'an', 'and', 'or', 'but', 'in', 'on', 'at', 'to', 'for',
            'of', 'with', 'by', 'from', 'as', 'is', 'was', 'are', 'been', 'be',
            'have', 'has', 'had', 'do', 'does', 'did', 'will', 'would', 'could',
            'should', 'may', 'might', 'must', 'shall', 'can', 'need', 'dare',
            'ought', 'used', 'official', 'video', 'audio', 'lyrics', 'hd', 'hq',
            'full', 'album', 'live', 'version', 'remastered', 'remix', 'ft', 'feat'
        }
        
        keywords = [w for w in title_words if w not in stop_words and len(w) > 2]
        
        if not keywords:
            return queryset.none()
        
        # Build Q objects
        q_objects = Q()
        for keyword in keywords[:TITLE_KEYWORD_LIMIT]:
            q_objects |= Q(title__icontains=keyword)
        
        return queryset.filter(q_objects)


NOT_THE_CURRENT_TRACK_MESSAGE = 'Feedback is only accepted for the track this radio session is playing'


def _not_the_current_track():
    """Radio learns only from the track it chose last. A replayed or hand-picked track is not that."""
    return Response({'error': NOT_THE_CURRENT_TRACK_MESSAGE}, status=status.HTTP_409_CONFLICT)


class RadioSkipView(ApiBaseView):
    """Report that a track was skipped"""

    @transaction.atomic
    def post(self, request):
        try:
            # Check the current ID under the same lock as the history update.
            session = RadioSession.objects.select_for_update().get(user=request.user, is_active=True)
        except RadioSession.DoesNotExist:
            return Response(
                {'error': 'No active radio session'},
                status=status.HTTP_404_NOT_FOUND
            )
        
        feedback = RadioSkipSerializer(data=request.data)
        if not feedback.is_valid():
            return Response(
                {'error': 'Invalid data', 'details': feedback.errors},
                status=status.HTTP_400_BAD_REQUEST
            )
        youtube_id = feedback.validated_data['youtube_id']
        listen_duration = feedback.validated_data['listen_duration']
        track_duration = feedback.validated_data['track_duration']
        if youtube_id != session.current_youtube_id:
            return _not_the_current_track()

        # Get track info for learning
        try:
            audio = Audio.objects.get(youtube_id=youtube_id, owner=request.user)
            channel_id = audio.channel_id
            
            # Learn from skip - if skipped early, mark channel as less preferred
            if track_duration > 0 and listen_duration / track_duration < 0.3:
                session.learn_from_channel(channel_id, positive=False)
            
        except Audio.DoesNotExist:
            channel_id = ''
        
        # Record skip
        session.add_to_history(youtube_id, was_skipped=True)
        
        # Store feedback for future learning
        RadioTrackFeedback.objects.create(
            user=request.user,
            youtube_id=youtube_id,
            channel_id=channel_id,
            feedback_type=SKIPPED_FEEDBACK,
            seed_youtube_id=session.seed_youtube_id,
            radio_mode=session.mode,
            listen_duration=listen_duration,
            track_duration=track_duration,
        )
        
        return Response({
            'message': 'Skip recorded',
            'learning_applied': True,
        })


class RadioLikeView(ApiBaseView):
    """Report that user liked a track during radio (favorited or played through)"""
    
    @transaction.atomic
    def post(self, request):
        try:
            session = RadioSession.objects.select_for_update().get(user=request.user, is_active=True)
        except RadioSession.DoesNotExist:
            return Response(
                {'error': 'No active radio session'},
                status=status.HTTP_404_NOT_FOUND
            )
        
        feedback = RadioLikeSerializer(data=request.data)
        if not feedback.is_valid():
            return Response(
                {'error': 'Invalid data', 'details': feedback.errors},
                status=status.HTTP_400_BAD_REQUEST
            )
        youtube_id = feedback.validated_data['youtube_id']
        feedback_type = feedback.validated_data['feedback_type']
        listen_duration = feedback.validated_data['listen_duration']
        track_duration = feedback.validated_data['track_duration']
        if youtube_id != session.current_youtube_id:
            return _not_the_current_track()

        # Get track info for learning
        try:
            audio = Audio.objects.get(youtube_id=youtube_id, owner=request.user)
            channel_id = audio.channel_id
            
            # Learn from positive interaction
            session.learn_from_channel(channel_id, positive=True)
            
        except Audio.DoesNotExist:
            channel_id = ''
        
        # Store feedback
        RadioTrackFeedback.objects.create(
            user=request.user,
            youtube_id=youtube_id,
            channel_id=channel_id,
            feedback_type=feedback_type,
            seed_youtube_id=session.seed_youtube_id,
            radio_mode=session.mode,
            listen_duration=listen_duration,
            track_duration=track_duration,
        )
        
        return Response({
            'message': 'Feedback recorded',
            'learning_applied': True,
        })


class RadioSettingsView(ApiBaseView):
    """Update radio settings"""
    
    def get(self, request):
        """Get current radio settings"""
        try:
            session = RadioSession.objects.get(user=request.user)
            return Response({
                'variety_level': session.variety_level,
                'max_history_size': session.max_history_size,
                'liked_channels_count': len(session.liked_channels),
                'disliked_channels_count': len(session.disliked_channels),
            })
        except RadioSession.DoesNotExist:
            return Response({
                'variety_level': 50,
                'max_history_size': 50,
                'liked_channels_count': 0,
                'disliked_channels_count': 0,
            })
    
    @transaction.atomic
    def post(self, request):
        """Update radio settings"""
        try:
            session = RadioSession.objects.select_for_update().get(user=request.user)
        except RadioSession.DoesNotExist:
            return Response(
                {'error': 'No radio session exists'},
                status=status.HTTP_404_NOT_FOUND
            )
        
        serializer = RadioSettingsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        settings = serializer.validated_data
        if 'variety_level' in settings:
            session.variety_level = settings['variety_level']
        if 'max_history_size' in settings:
            session.max_history_size = settings['max_history_size']
            session.played_youtube_ids = session.played_youtube_ids[-session.max_history_size:]

        if settings.get('reset_learning') is True:
            session.liked_channels = []
            session.disliked_channels = []
        
        session.save(update_fields=[
            'variety_level', 'max_history_size', 'played_youtube_ids',
            'liked_channels', 'disliked_channels', 'updated_at',
        ])
        
        return Response({
            'message': 'Settings updated',
            'variety_level': session.variety_level,
            'max_history_size': session.max_history_size,
        })
