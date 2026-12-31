"""Achievement checking and unlocking service"""

from functools import cached_property

from django.db import transaction
from django.db.models import Count, F, Sum
from django.db.models.functions import ExtractHour, ExtractWeekDay, TruncWeek
from django.utils import timezone
from stats.models import Achievement, ListeningHistory, ListeningStreak
from stats.time_ranges import listening_dates, listening_streaks
from audio.models import Audio


TIME_MILESTONES = [
    (1, 'hours_1'),
    (10, 'hours_10'),
    (24, 'hours_24'),
    (100, 'hours_100'),
    (500, 'hours_500'),
    (1000, 'hours_1000'),
]
ARTIST_MILESTONES = [
    (10, 'artists_10'),
    (50, 'artists_50'),
    (100, 'artists_100'),
    (500, 'artists_500'),
]
CHANNEL_MILESTONES = [
    (5, 'channels_5'),
    (25, 'channels_25'),
    (50, 'channels_50'),
    (100, 'channels_100'),
]
GENRE_MASTER_GENRES = 10
COMPLETIONIST_TRACKS = 100
COLLECTOR_LIBRARY_SIZE = 500
SUPERFAN_PLAYS = 50
WEEKEND_WARRIOR_TRACKS = 50


def _awards(milestones):
    return frozenset(award for _, award in milestones)


TIME_AWARDS = _awards(TIME_MILESTONES)
ARTIST_AWARDS = _awards(ARTIST_MILESTONES)
CHANNEL_AWARDS = _awards(CHANNEL_MILESTONES)
SPECIAL_AWARDS = frozenset({'genre_master', 'completionist', 'collector', 'superfan', 'weekend_warrior'})
# Awards decided by a total over the account's history or library. Each total is read only
# while an award that needs it is still locked, so recording a play gets cheaper as they unlock.
TOTAL_BASED_AWARDS = TIME_AWARDS | ARTIST_AWARDS | CHANNEL_AWARDS | SPECIAL_AWARDS


class ListeningTotals:
    """One account's totals, each read from the database the first time it is asked for."""

    def __init__(self, user):
        self.user = user
        self.history = ListeningHistory.objects.filter(user=user)

    @cached_property
    def total_tracks(self):
        return self.history.count()

    @cached_property
    def total_hours(self):
        return (self.history.aggregate(total=Sum('duration_listened'))['total'] or 0) / 3600

    @cached_property
    def unique_artists(self):
        return self.history.exclude(artist='').values('artist').distinct().count()

    @cached_property
    def unique_channels(self):
        return self.history.values('channel_name').distinct().count()

    @cached_property
    def unique_genres(self):
        return self.history.exclude(genre='').values('genre').distinct().count()

    @cached_property
    def completed_tracks(self):
        return self.history.filter(completed=True).count()

    @cached_property
    def library_size(self):
        return Audio.objects.filter(owner=self.user).count()

    @cached_property
    def weekend_tracks(self):
        # A Monday-based week keeps Saturday and Sunday together even across New Year.
        zone = timezone.get_default_timezone()
        return (
            self.history.annotate(weekday=ExtractWeekDay('listened_at', tzinfo=zone))
            .filter(weekday__in=[1, 7])
            .values(week=TruncWeek('listened_at', tzinfo=zone))
            .annotate(plays=Count('pk'))
            .order_by('-plays')
            .values_list('plays', flat=True).first() or 0
        )

    @cached_property
    def top_artist(self):
        """The most played artist as {'artist', 'plays'}, or None before any artist was played."""
        return self.history.exclude(artist='').values('artist').annotate(plays=Count('id')).order_by('-plays').first()

    @cached_property
    def streaks(self):
        return listening_streaks(listening_dates(self.history))


class AchievementService:
    """Service to check and unlock achievements"""
    
    def __init__(self, user):
        self.user = user
        self.new_achievements = []
    
    def check_all_achievements(self):
        """Check and unlock all applicable achievements"""
        self.new_achievements = []
        
        totals = ListeningTotals(self.user)
        self._check_track_milestones(totals.total_tracks)
        self._check_streak_milestones(*totals.streaks)
        self._check_total_based_awards(totals, TOTAL_BASED_AWARDS)
        # A full check also recovers missed badges for plays delivered by older clients.
        hours = ListeningHistory.objects.filter(user=self.user).order_by().annotate(
            hour=ExtractHour('listened_at')
        ).values_list('hour', flat=True).distinct()
        self._check_listening_hours(set(hours))
        
        return self.new_achievements
    
    def record_daily_listen(self, entry):
        """Count a newly inserted play in the same transaction as its history row."""
        day, created = ListeningStreak.objects.get_or_create(
            user=self.user,
            date=timezone.localdate(entry.listened_at),
            defaults={'tracks_played': 1, 'duration_listened': entry.duration_listened},
        )
        if not created:
            ListeningStreak.objects.filter(pk=day.pk).update(
                tracks_played=F('tracks_played') + 1,
                duration_listened=F('duration_listened') + entry.duration_listened,
            )

    @transaction.atomic
    def check_after_listen(self, entry):
        """Claim the saved event once. Any failure rolls back both the claim and its badges."""
        self.new_achievements = []
        pending = ListeningHistory.objects.filter(pk=entry.pk, user=self.user, achievements_pending=True)
        if not pending.update(achievements_pending=False):
            return []

        total_tracks = ListeningHistory.objects.filter(user=self.user).count()
        self._check_track_milestones(total_tracks)
        self._check_listening_hours({timezone.localtime(entry.listened_at).hour})
        # A late delivery can complete a streak that has already ended.
        self._check_streak_milestones(*self._calculate_streaks())
        self._check_total_based_awards(ListeningTotals(self.user), self._still_locked(TOTAL_BASED_AWARDS))
        return self.new_achievements

    def _still_locked(self, awards):
        unlocked = Achievement.objects.filter(user=self.user, achievement_type__in=awards)
        return awards - set(unlocked.values_list('achievement_type', flat=True))

    def _check_total_based_awards(self, totals, wanted):
        """Apply the rules for the awards in `wanted`, reading only the totals those rules need."""
        if wanted & TIME_AWARDS:
            self._check_time_milestones(totals.total_hours)
        if wanted & ARTIST_AWARDS:
            self._check_artist_milestones(totals.unique_artists)
        if wanted & CHANNEL_AWARDS:
            self._check_channel_milestones(totals.unique_channels)
        self._check_special_achievements(totals, wanted & SPECIAL_AWARDS)

    def _check_listening_hours(self, hours):
        if hours.intersection(range(5)):
            self._unlock_achievement('night_owl')
        if hours.intersection({4, 5}):
            self._unlock_achievement('early_bird')
    
    def _get_user_stats(self):
        """Every total at once, for the progress display."""
        totals = ListeningTotals(self.user)
        current_streak, longest_streak = totals.streaks
        top_artist = totals.top_artist
        return {
            'total_tracks': totals.total_tracks,
            'total_hours': totals.total_hours,
            'unique_artists': totals.unique_artists,
            'unique_channels': totals.unique_channels,
            'unique_genres': totals.unique_genres,
            'completed_tracks': totals.completed_tracks,
            'library_size': totals.library_size,
            'current_streak': current_streak,
            'longest_streak': longest_streak,
            'weekend_tracks': totals.weekend_tracks,
            'top_artist_plays': top_artist['plays'] if top_artist else 0,
            'top_artist': top_artist['artist'] if top_artist else None,
        }
    
    def _calculate_streaks(self):
        """Calculate current and longest listening streaks"""
        return listening_streaks(listening_dates(ListeningHistory.objects.filter(user=self.user)))
    
    def _check_track_milestones(self, total_tracks):
        """Check track listening milestones"""
        thresholds = [
            (10, 'tracks_10'),
            (50, 'tracks_50'),
            (100, 'tracks_100'),
            (500, 'tracks_500'),
            (1000, 'tracks_1000'),
            (5000, 'tracks_5000'),
            (10000, 'tracks_10000'),
        ]
        
        for threshold, achievement_type in thresholds:
            if total_tracks >= threshold:
                self._unlock_achievement(achievement_type)
    
    def _check_time_milestones(self, total_hours):
        """Check listening time milestones"""
        for threshold, achievement_type in TIME_MILESTONES:
            if total_hours >= threshold:
                self._unlock_achievement(achievement_type)
    
    def _check_streak_milestones(self, current_streak, longest_streak):
        """Check streak milestones"""
        max_streak = max(current_streak, longest_streak)
        thresholds = [
            (3, 'streak_3'),
            (7, 'streak_7'),
            (14, 'streak_14'),
            (30, 'streak_30'),
            (60, 'streak_60'),
            (90, 'streak_90'),
            (180, 'streak_180'),
            (365, 'streak_365'),
        ]
        
        for threshold, achievement_type in thresholds:
            if max_streak >= threshold:
                self._unlock_achievement(achievement_type)
    
    def _check_artist_milestones(self, unique_artists):
        """Check artist variety milestones"""
        for threshold, achievement_type in ARTIST_MILESTONES:
            if unique_artists >= threshold:
                self._unlock_achievement(achievement_type)
    
    def _check_channel_milestones(self, unique_channels):
        """Check channel variety milestones"""
        for threshold, achievement_type in CHANNEL_MILESTONES:
            if unique_channels >= threshold:
                self._unlock_achievement(achievement_type)
    
    def _check_special_achievements(self, totals, wanted):
        """Check the special awards named in `wanted`; a total is read only for an award that is."""
        if 'genre_master' in wanted and totals.unique_genres >= GENRE_MASTER_GENRES:
            self._unlock_achievement('genre_master')

        if 'completionist' in wanted and totals.completed_tracks >= COMPLETIONIST_TRACKS:
            self._unlock_achievement('completionist')

        if 'collector' in wanted and totals.library_size >= COLLECTOR_LIBRARY_SIZE:
            self._unlock_achievement('collector')

        if 'weekend_warrior' in wanted and totals.weekend_tracks >= WEEKEND_WARRIOR_TRACKS:
            self._unlock_achievement('weekend_warrior')

        if 'superfan' not in wanted:
            return
        top_artist = totals.top_artist
        if top_artist and top_artist['plays'] >= SUPERFAN_PLAYS:
            self._unlock_achievement('superfan', {'artist': top_artist['artist']})
    
    def _unlock_achievement(self, achievement_type, context=None):
        """Unlock an achievement if not already unlocked"""
        achievement, created = Achievement.objects.get_or_create(
            user=self.user,
            achievement_type=achievement_type,
            defaults={'context': context or {}},
        )
        if created:
            self.new_achievements.append(achievement)
            return achievement
        return None
    
    @staticmethod
    def get_achievement_progress(user):
        """Get progress towards all achievements"""
        service = AchievementService(user)
        stats = service._get_user_stats()
        details = Achievement.get_achievement_details()
        
        unlocked = set(
            Achievement.objects.filter(user=user).values_list('achievement_type', flat=True)
        )
        
        progress = []
        
        for achievement_type, info in details.items():
            is_unlocked = achievement_type in unlocked
            
            # Calculate progress based on type
            current_value = 0
            if achievement_type.startswith('tracks_'):
                current_value = stats['total_tracks']
            elif achievement_type.startswith('hours_'):
                current_value = stats['total_hours']
            elif achievement_type.startswith('streak_'):
                current_value = max(stats['current_streak'], stats['longest_streak'])
            elif achievement_type.startswith('artists_'):
                current_value = stats['unique_artists']
            elif achievement_type.startswith('channels_'):
                current_value = stats['unique_channels']
            elif achievement_type == 'genre_master':
                current_value = stats['unique_genres']
            elif achievement_type == 'completionist':
                current_value = stats['completed_tracks']
            elif achievement_type == 'collector':
                current_value = stats['library_size']
            elif achievement_type == 'superfan':
                current_value = stats['top_artist_plays']
            elif achievement_type == 'weekend_warrior':
                current_value = stats['weekend_tracks']
            elif achievement_type in ['night_owl', 'early_bird']:
                current_value = 1 if is_unlocked else 0
            
            threshold = info.get('threshold', 1)
            progress_percent = min(100, int((current_value / threshold) * 100)) if threshold > 0 else 100
            
            progress.append({
                'type': achievement_type,
                'name': info['name'],
                'icon': info['icon'],
                'description': info['description'],
                'threshold': threshold,
                'current': current_value,
                'progress': progress_percent,
                'unlocked': is_unlocked,
            })
        
        return progress
