/**
 * Listening History Page
 * 
 * Shows a timeline of recently played tracks with:
 * - Grouped by time periods (Today, Yesterday, This Week, etc.)
 * - "On This Day" memories section
 * - Jump back to where you left off
 * - Clear history options
 */

import { useState, useEffect, useCallback, useMemo, memo } from 'react';
import {
  Box,
  Typography,
  Card,
  CardContent,
  Grid,
  CircularProgress,
  List,
  ListItem,
  ListItemAvatar,
  ListItemText,
  Avatar,
  IconButton,
  Chip,
  Divider,
  Button,
  Dialog,
  DialogTitle,
  DialogContent,
  DialogActions,
  Alert,
  Skeleton,
  Tooltip,
  useTheme,
  useMediaQuery,
  alpha,
  Collapse,
  Paper,
  Fab,
  Zoom,
} from '@mui/material';
import {
  History as HistoryIcon,
  PlayArrow as PlayIcon,
  Today as TodayIcon,
  CalendarMonth as CalendarIcon,
  AccessTime as TimeIcon,
  Delete as DeleteIcon,
  ExpandMore as ExpandMoreIcon,
  ExpandLess as ExpandLessIcon,
  MusicNote as MusicNoteIcon,
  CheckCircle as CheckCircleIcon,
  Celebration as CelebrationIcon,
  Refresh as RefreshIcon,
  KeyboardArrowUp as KeyboardArrowUpIcon,
} from '@mui/icons-material';
import { useTranslation } from 'react-i18next';
import { formatDate, formatDateTime } from '../utils/formatDate';
import { statsAPI } from '../api/client';
import { useFavoriteEdits } from '../hooks/useFavoriteEdits';
import type { Audio } from '../types';
import ScrollingText from '../components/ScrollingText';
import { NowPlayingBadge } from '../components/NowPlayingIndicator';
import { useIsNowPlaying } from '../context/NowPlayingContext';
import { nowPlayingItemSx, nowPlayingTitleSx } from '../theme/nowPlaying';

interface HistoryEntry {
  id: number;
  audio_id: number;
  youtube_id: string;
  title: string;
  artist: string;
  channel_name: string;
  genre: string;
  thumbnail_url: string;
  listened_at: string;
  duration_listened: number;
  duration: number;
  is_favorite: boolean;
  completed: boolean;
}

interface OnThisDayData {
  [key: string]: {
    label: string;
    date: string;
    tracks: HistoryEntry[];
    count: number;
  };
}

interface GroupedHistory {
  key: string;
  label: string;
  entries: HistoryEntry[];
}

interface ListeningHistoryPageProps {
  onTrackSelect?: (audio: Audio) => void;
}

// Format duration helper
const formatDuration = (seconds: number) => {
  const mins = Math.floor(seconds / 60);
  const secs = seconds % 60;
  return `${mins}:${secs.toString().padStart(2, '0')}`;
};

// Format time ago helper
const formatTimeAgo = (dateStr: string, t: (key: string, options?: Record<string, unknown>) => string) => {
  const date = new Date(dateStr);
  const now = new Date();
  const diffMs = now.getTime() - date.getTime();
  const diffMins = Math.floor(diffMs / 60000);
  const diffHours = Math.floor(diffMs / 3600000);
  const diffDays = Math.floor(diffMs / 86400000);

  if (diffMins < 1) return t('listeningHistory.timeAgo.justNow');
  if (diffMins < 60) return t('listeningHistory.timeAgo.minutesAgo', { count: diffMins });
  if (diffHours < 24) return t('listeningHistory.timeAgo.hoursAgo', { count: diffHours });
  if (diffDays < 7) return t('listeningHistory.timeAgo.daysAgo', { count: diffDays });
  return formatDate(date);
};

// Memoized History Entry Component - defined OUTSIDE of main component
const HistoryEntryItem = memo(({ 
  entry, 
  onPlay,
  t,
  isCurrentTrack,
}: { 
  entry: HistoryEntry;
  onPlay: (entry: HistoryEntry) => void;
  t: (key: string, options?: Record<string, unknown>) => string;
  isCurrentTrack: boolean;
}) => {
  const theme = useTheme();
  const isNarrow = useMediaQuery(theme.breakpoints.down('sm'));

  return (
    <ListItem
      sx={{
        borderRadius: 2,
        mb: 0.5,
        gap: 1,
        cursor: 'pointer',
        transition: 'background-color 0.15s ease',
        '&:hover': {
          bgcolor: alpha(theme.palette.primary.main, 0.08),
        },
        ...(isCurrentTrack && nowPlayingItemSx),
      }}
      onClick={() => onPlay(entry)}
    >
      <ListItemAvatar sx={{ position: 'relative' }}>
        <Avatar
          src={entry.thumbnail_url}
          variant="rounded"
          sx={{
            width: 56,
            height: 56,
            boxShadow: 2,
          }}
        >
          <MusicNoteIcon />
        </Avatar>
        {isCurrentTrack && <NowPlayingBadge />}
      </ListItemAvatar>
      <ListItemText
        sx={{ ml: 1, my: 0, minWidth: 0 }}
        primary={
          <ScrollingText variant="body1" fontWeight={500} sx={isCurrentTrack ? nowPlayingTitleSx : undefined}>
            {entry.title}
          </ScrollingText>
        }
        secondary={
          <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, mt: 0.5, minWidth: 0 }}>
            <Typography variant="body2" color="text.secondary" noWrap>
              {entry.artist || entry.channel_name}
            </Typography>
            <Typography variant="caption" color="text.disabled">•</Typography>
            <Typography variant="caption" color="text.secondary" sx={{ flexShrink: 0 }}>
              {formatDuration(entry.duration_listened)}
            </Typography>
          </Box>
        }
      />
      {/* Right cluster in normal flow (replaces absolutely-positioned ListItemSecondaryAction
          so the date/badge/play controls always reserve real space and never overlap). On
          narrow screens it stacks: play on top, completed-badge + date underneath. */}
      <Box
        sx={{
          display: 'flex',
          flexShrink: 0,
          flexDirection: isNarrow ? 'column' : 'row',
          alignItems: isNarrow ? 'flex-end' : 'center',
          gap: isNarrow ? 0.25 : 1,
        }}
      >
        <IconButton
          size="small"
          color="primary"
          aria-label={t('listeningHistory.actions.play')}
          onClick={(e) => {
            e.stopPropagation();
            onPlay(entry);
          }}
          sx={{ order: isNarrow ? 0 : 2 }}
        >
          <PlayIcon />
        </IconButton>
        <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.5, order: 1 }}>
          {entry.completed && (
            <Tooltip title={t('listeningHistory.completed')}>
              <CheckCircleIcon
                color="success"
                aria-label={t('listeningHistory.completed')}
                sx={{ fontSize: 18 }}
              />
            </Tooltip>
          )}
          <Tooltip title={formatDateTime(entry.listened_at)}>
            <Typography variant="caption" color="text.secondary" noWrap>
              {formatTimeAgo(entry.listened_at, t)}
            </Typography>
          </Tooltip>
        </Box>
      </Box>
    </ListItem>
  );
});

// Memoized Section Header
const SectionHeader = memo(({ 
  sectionKey,
  label, 
  count, 
  isExpanded, 
  onToggle 
}: { 
  sectionKey: string;
  label: string; 
  count: number; 
  isExpanded: boolean; 
  onToggle: () => void;
}) => (
  <Box 
    sx={{ 
      display: 'flex', 
      alignItems: 'center', 
      gap: 1, 
      mb: 1,
      cursor: 'pointer',
      userSelect: 'none',
      py: 0.5,
    }}
    onClick={onToggle}
  >
    {sectionKey === 'today' && <TodayIcon color="primary" fontSize="small" />}
    {sectionKey === 'yesterday' && <TimeIcon color="secondary" fontSize="small" />}
    {!['today', 'yesterday'].includes(sectionKey) && <CalendarIcon color="action" fontSize="small" />}
    <Typography variant="subtitle1" fontWeight={600} color="text.primary">
      {label}
    </Typography>
    <Chip 
      label={count} 
      size="small" 
      variant="outlined"
      sx={{ height: 20, fontSize: '0.7rem' }}
    />
    <Box sx={{ flex: 1 }} />
    <IconButton size="small">
      {isExpanded ? <ExpandLessIcon /> : <ExpandMoreIcon />}
    </IconButton>
  </Box>
));

export default function ListeningHistoryPage({ onTrackSelect }: ListeningHistoryPageProps) {
  const { t } = useTranslation();
  const isNowPlaying = useIsNowPlaying();
  const theme = useTheme();
  const [history, setHistory] = useState<HistoryEntry[]>([]);
  const { edits, reset: resetFavoriteEdits } = useFavoriteEdits();
  const [onThisDay, setOnThisDay] = useState<OnThisDayData>({});
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [page, setPage] = useState(1);
  const [totalPages, setTotalPages] = useState(1);
  const [error, setError] = useState<string | null>(null);
  const [clearDialogOpen, setClearDialogOpen] = useState(false);
  const [showScrollTop, setShowScrollTop] = useState(false);
  
  // Use a Set for collapsed sections (more efficient)
  const [collapsedSections, setCollapsedSections] = useState<Set<string>>(new Set());
  const [onThisDayExpanded, setOnThisDayExpanded] = useState(true);

  // Scroll handler for showing/hiding scroll-to-top button
  // Need to find the scrollable parent container since App.tsx has overflow:auto on the content area
  useEffect(() => {
    const handleScroll = (e: Event) => {
      const target = e.target as HTMLElement;
      if (target) {
        setShowScrollTop(target.scrollTop > 400);
      }
    };
    
    // Find the scrollable parent - it's the Box with overflow: auto in App.tsx
    const findScrollableParent = () => {
      let element = document.querySelector('[data-history-page]')?.parentElement;
      while (element) {
        const style = window.getComputedStyle(element);
        if (style.overflow === 'auto' || style.overflowY === 'auto' || 
            style.overflow === 'scroll' || style.overflowY === 'scroll') {
          return element;
        }
        element = element.parentElement;
      }
      return null;
    };
    
    const scrollContainer = findScrollableParent();
    if (scrollContainer) {
      scrollContainer.addEventListener('scroll', handleScroll, { passive: true });
      return () => scrollContainer.removeEventListener('scroll', handleScroll);
    }
    
    // Fallback to window
    const windowScroll = () => {
      const scrollTop = window.scrollY || document.documentElement.scrollTop;
      setShowScrollTop(scrollTop > 400);
    };
    window.addEventListener('scroll', windowScroll, { passive: true });
    return () => window.removeEventListener('scroll', windowScroll);
  }, []);

  // Scroll to top function
  const scrollToTop = useCallback(() => {
    // Find the scrollable parent
    const findScrollableParent = () => {
      let element = document.querySelector('[data-history-page]')?.parentElement;
      while (element) {
        const style = window.getComputedStyle(element);
        if (style.overflow === 'auto' || style.overflowY === 'auto' || 
            style.overflow === 'scroll' || style.overflowY === 'scroll') {
          return element;
        }
        element = element.parentElement;
      }
      return null;
    };
    
    const scrollContainer = findScrollableParent();
    if (scrollContainer) {
      scrollContainer.scrollTo({ top: 0, behavior: 'smooth' });
    } else {
      window.scrollTo({ top: 0, behavior: 'smooth' });
    }
  }, []);

  // Load history
  const loadHistory = useCallback(async (pageNum: number = 1, append: boolean = false) => {
    try {
      if (pageNum === 1) {
        resetFavoriteEdits();
        setLoading(true);
      } else {
        setLoadingMore(true);
      }
      setError(null);
      
      const response = await statsAPI.history({ page: pageNum, page_size: 100 });
      
      if (append) {
        setHistory(prev => [...prev, ...response.data.results]);
      } else {
        setHistory(response.data.results);
      }
      setPage(pageNum);
      setTotalPages(response.data.total_pages);
    } catch (err: any) {
      setError(err.message || t('listeningHistory.errors.loadFailed'));
    } finally {
      setLoading(false);
      setLoadingMore(false);
    }
  }, [t, resetFavoriteEdits]);

  // Load "On This Day" data
  const loadOnThisDay = useCallback(async () => {
    try {
      const response = await statsAPI.onThisDay();
      setOnThisDay(response.data);
    } catch (err) {
      console.error('Failed to load On This Day data:', err);
    }
  }, []);

  useEffect(() => {
    loadHistory();
    loadOnThisDay();
  }, [loadHistory, loadOnThisDay]);

  // Group history entries by time period - using useMemo instead of useCallback
  const groupedHistory = useMemo((): GroupedHistory[] => {
    if (history.length === 0) return [];
    
    const groups: Record<string, HistoryEntry[]> = {};
    const now = new Date();
    // Match the listener's browser-local timestamps. Weeks start on Sunday,
    // and adjacent midnights can be 23 or 25 hours apart.
    const midnightDaysAgo = (days: number) => new Date(now.getFullYear(), now.getMonth(), now.getDate() - days);
    const today = midnightDaysAgo(0);
    const yesterday = midnightDaysAgo(1);
    const thisWeekStart = midnightDaysAgo(now.getDay());
    const lastWeekStart = midnightDaysAgo(now.getDay() + 7);
    const thisMonthStart = new Date(now.getFullYear(), now.getMonth(), 1);
    const lastMonthStart = new Date(now.getFullYear(), now.getMonth() - 1, 1);

    for (const entry of history) {
      const date = new Date(entry.listened_at);
      let groupKey: string;

      if (date >= today) {
        groupKey = 'today';
      } else if (date >= yesterday) {
        groupKey = 'yesterday';
      } else if (date >= thisWeekStart) {
        groupKey = 'thisWeek';
      } else if (date >= lastWeekStart) {
        groupKey = 'lastWeek';
      } else if (date >= thisMonthStart) {
        groupKey = 'thisMonth';
      } else if (date >= lastMonthStart) {
        groupKey = 'lastMonth';
      } else {
        groupKey = formatDate(date, { month: 'long', year: 'numeric' });
      }

      if (!groups[groupKey]) {
        groups[groupKey] = [];
      }
      groups[groupKey].push(entry);
    }

    const orderedKeys = ['today', 'yesterday', 'thisWeek', 'lastWeek', 'thisMonth', 'lastMonth'];
    const result: GroupedHistory[] = [];
    const sectionLabels: Record<string, string> = {
      today: t('listeningHistory.groups.today'),
      yesterday: t('listeningHistory.groups.yesterday'),
      thisWeek: t('listeningHistory.groups.thisWeek'),
      lastWeek: t('listeningHistory.groups.lastWeek'),
      thisMonth: t('listeningHistory.groups.thisMonth'),
      lastMonth: t('listeningHistory.groups.lastMonth'),
    };

    for (const key of orderedKeys) {
      if (groups[key]) {
        result.push({ key, label: sectionLabels[key], entries: groups[key] });
        delete groups[key];
      }
    }

    // Add remaining groups (older months)
    const remainingKeys = Object.keys(groups).sort((a, b) => {
      const dateA = new Date(groups[a][0].listened_at);
      const dateB = new Date(groups[b][0].listened_at);
      return dateB.getTime() - dateA.getTime();
    });

    for (const key of remainingKeys) {
      result.push({ key, label: key, entries: groups[key] });
    }

    return result;
  }, [history, t]);

  // Handle track play - memoized to prevent child re-renders
  const handlePlayTrack = useCallback((entry: HistoryEntry) => {
    if (onTrackSelect) {
      const audio: Audio = {
        id: entry.audio_id,
        youtube_id: entry.youtube_id,
        title: entry.title,
        channel_name: entry.channel_name,
        thumbnail_url: entry.thumbnail_url,
        duration: entry.duration,
        file_size: 0,
        play_count: 0,
        is_favorite: edits.get(entry.audio_id) ?? entry.is_favorite,
      };
      onTrackSelect(audio);
    }
  }, [onTrackSelect, edits]);

  // Clear history - memoized
  const handleClearHistory = useCallback(async (days?: number) => {
    try {
      await statsAPI.clearHistory(days);
      setClearDialogOpen(false);
      loadHistory();
      loadOnThisDay();
    } catch (err) {
      console.error('Failed to clear history:', err);
    }
  }, [loadHistory, loadOnThisDay]);

  // Toggle section - simple and fast with Set
  const toggleSection = useCallback((label: string) => {
    setCollapsedSections(prev => {
      const next = new Set(prev);
      if (next.has(label)) {
        next.delete(label);
      } else {
        next.add(label);
      }
      return next;
    });
  }, []);

  // On This Day Section - memoized
  const OnThisDaySection = useMemo(() => {
    const hasMemories = Object.keys(onThisDay).length > 0;

    if (!hasMemories) return null;

    return (
      <Card 
        sx={{ 
          mb: 3, 
          background: `linear-gradient(135deg, ${alpha(theme.palette.secondary.main, 0.1)} 0%, ${alpha(theme.palette.primary.main, 0.1)} 100%)`,
          border: `1px solid ${alpha(theme.palette.secondary.main, 0.2)}`,
        }}
      >
        <CardContent>
          <Box 
            sx={{ 
              display: 'flex', 
              alignItems: 'center', 
              justifyContent: 'space-between',
              cursor: 'pointer',
              userSelect: 'none',
              mb: onThisDayExpanded ? 2 : 0,
            }}
            onClick={() => setOnThisDayExpanded(prev => !prev)}
          >
            <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
              <CelebrationIcon color="secondary" />
              <Typography variant="h6" fontWeight={600}>
                {t('listeningHistory.onThisDay.title')}
              </Typography>
              <Chip 
                label={t('listeningHistory.onThisDay.memoriesCount', { count: Object.keys(onThisDay).length })}
                size="small" 
                color="secondary"
                variant="outlined"
              />
            </Box>
            <IconButton size="small">
              {onThisDayExpanded ? <ExpandLessIcon /> : <ExpandMoreIcon />}
            </IconButton>
          </Box>

          <Collapse in={onThisDayExpanded} timeout={200}>
            <Grid container spacing={2}>
              {Object.entries(onThisDay).map(([key, period]) => (
                <Grid item xs={12} md={4} key={key}>
                  <Paper 
                    sx={{ 
                      p: 2, 
                      bgcolor: alpha(theme.palette.background.paper, 0.8),
                      height: '100%',
                    }}
                  >
                    <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, mb: 1 }}>
                      <CalendarIcon fontSize="small" color="primary" />
                      <Typography variant="subtitle1" fontWeight={600}>
                        {period.label}
                      </Typography>
                    </Box>
                    <Typography variant="caption" color="text.secondary" display="block" mb={1}>
                      {formatDate(period.date, { 
                        weekday: 'long', 
                        month: 'long', 
                        day: 'numeric',
                        year: 'numeric'
                      })}
                    </Typography>
                    <List dense sx={{ py: 0 }}>
                      {period.tracks.slice(0, 3).map((track) => (
                        <ListItem 
                          key={track.id}
                          sx={{ 
                            px: 0,
                            cursor: 'pointer',
                            borderRadius: 1,
                            '&:hover': { bgcolor: alpha(theme.palette.primary.main, 0.1) },
                            ...(isNowPlaying(track.youtube_id) && nowPlayingItemSx),
                          }}
                          onClick={() => handlePlayTrack(track)}
                        >
                          <ListItemAvatar sx={{ minWidth: 48 }}>
                            <Avatar 
                              src={track.thumbnail_url} 
                              variant="rounded"
                              sx={{ width: 40, height: 40 }}
                            >
                              <MusicNoteIcon />
                            </Avatar>
                          </ListItemAvatar>
                          <ListItemText
                            primary={
                              <ScrollingText
                                sx={{ fontSize: '0.875rem', fontWeight: 500, ...(isNowPlaying(track.youtube_id) && nowPlayingTitleSx) }}
                              >
                                {track.title}
                              </ScrollingText>
                            }
                            secondary={track.artist || track.channel_name}
                            secondaryTypographyProps={{ noWrap: true, fontSize: '0.75rem' }}
                          />
                          <IconButton aria-label={t('player.a11y.play')} 
                            size="small" 
                            color="primary"
                            onClick={(e) => {
                              e.stopPropagation();
                              handlePlayTrack(track);
                            }}
                          >
                            <PlayIcon fontSize="small" />
                          </IconButton>
                        </ListItem>
                      ))}
                    </List>
                    {period.tracks.length > 3 && (
                      <Typography variant="caption" color="text.secondary" sx={{ mt: 1, display: 'block' }}>
                        {t('listeningHistory.moreTracks', { count: period.tracks.length - 3 })}
                      </Typography>
                    )}
                  </Paper>
                </Grid>
              ))}
            </Grid>
          </Collapse>
        </CardContent>
      </Card>
    );
  }, [onThisDay, onThisDayExpanded, theme, handlePlayTrack, t]);

  if (loading) {
    return (
      <Box sx={{ p: 3 }}>
        <Skeleton variant="rectangular" height={200} sx={{ mb: 3, borderRadius: 2 }} />
        {[1, 2, 3, 4, 5].map(i => (
          <Skeleton key={i} variant="rectangular" height={72} sx={{ mb: 1, borderRadius: 2 }} />
        ))}
      </Box>
    );
  }

  if (error) {
    return (
      <Box sx={{ p: 3 }}>
        <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>
        <Button variant="contained" onClick={() => loadHistory()}>{t('listeningHistory.actions.retry')}</Button>
      </Box>
    );
  }

  return (
    <Box data-history-page>
      {/* Header */}
      <Box sx={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', mb: 3 }}>
        <Box sx={{ display: 'flex', alignItems: 'center', gap: 2 }}>
          <HistoryIcon sx={{ fontSize: 32, color: 'primary.main' }} />
          <Box>
            <Typography variant="h4" fontWeight={700}>
              {t('listeningHistory.title')}
            </Typography>
            <Typography variant="body2" color="text.secondary">
              {t('listeningHistory.trackCount', { count: history.length })}
            </Typography>
          </Box>
        </Box>
        <Box sx={{ display: 'flex', gap: 1 }}>
          <Tooltip title={t('listeningHistory.actions.refresh')}>
            <IconButton onClick={() => { loadHistory(); loadOnThisDay(); }}>
              <RefreshIcon />
            </IconButton>
          </Tooltip>
          <Button 
            variant="outlined" 
            color="error" 
            startIcon={<DeleteIcon />}
            onClick={() => setClearDialogOpen(true)}
          >
            {t('listeningHistory.actions.clear')}
          </Button>
        </Box>
      </Box>

      {/* On This Day Section */}
      {OnThisDaySection}

      {/* History Timeline */}
      {groupedHistory.length === 0 ? (
        <Card sx={{ textAlign: 'center', py: 8 }}>
          <MusicNoteIcon sx={{ fontSize: 64, color: 'text.disabled', mb: 2 }} />
          <Typography variant="h6" color="text.secondary">
            {t('listeningHistory.empty.title')}
          </Typography>
          <Typography variant="body2" color="text.disabled">
            {t('listeningHistory.empty.description')}
          </Typography>
        </Card>
      ) : (
        groupedHistory.map((group) => {
          const isExpanded = !collapsedSections.has(group.key);
          return (
            <Box key={group.key} sx={{ mb: 3 }}>
              <SectionHeader
                sectionKey={group.key}
                label={group.label}
                count={group.entries.length}
                isExpanded={isExpanded}
                onToggle={() => toggleSection(group.key)}
              />
              
              <Collapse in={isExpanded} timeout={150} unmountOnExit>
                <Card variant="outlined" sx={{ borderRadius: 2 }}>
                  <List sx={{ py: 0 }}>
                    {group.entries.slice(0, 50).map((entry, index) => (
                      <Box key={entry.id}>
                        <HistoryEntryItem
                          entry={entry}
                          onPlay={handlePlayTrack}
                          t={t}
                          isCurrentTrack={isNowPlaying(entry.youtube_id)}
                        />
                        {index < Math.min(group.entries.length, 50) - 1 && <Divider variant="inset" />}
                      </Box>
                    ))}
                    {group.entries.length > 50 && (
                      <Box sx={{ p: 2, textAlign: 'center' }}>
                        <Typography variant="caption" color="text.secondary">
                          {t('listeningHistory.showingFirst50', { count: group.entries.length })}
                        </Typography>
                      </Box>
                    )}
                  </List>
                </Card>
              </Collapse>
            </Box>
          );
        })
      )}

      {/* Load More */}
      {page < totalPages && (
        <Box sx={{ display: 'flex', justifyContent: 'center', mt: 3 }}>
          <Button
            variant="outlined"
            onClick={() => loadHistory(page + 1, true)}
            disabled={loadingMore}
            startIcon={loadingMore ? <CircularProgress size={16} /> : null}
          >
            {loadingMore ? t('listeningHistory.actions.loading') : t('listeningHistory.actions.loadMore')}
          </Button>
        </Box>
      )}

      {/* Clear History Dialog */}
      <Dialog open={clearDialogOpen} onClose={() => setClearDialogOpen(false)}>
        <DialogTitle>{t('listeningHistory.clearDialog.title')}</DialogTitle>
        <DialogContent>
          <Typography gutterBottom>
            {t('listeningHistory.clearDialog.chooseAmount')}
          </Typography>
          <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1, mt: 2 }}>
            <Button 
              variant="outlined" 
              onClick={() => handleClearHistory(7)}
              fullWidth
            >
              {t('listeningHistory.clearDialog.olderThan1Week')}
            </Button>
            <Button 
              variant="outlined" 
              onClick={() => handleClearHistory(30)}
              fullWidth
            >
              {t('listeningHistory.clearDialog.olderThan1Month')}
            </Button>
            <Button 
              variant="outlined" 
              onClick={() => handleClearHistory(90)}
              fullWidth
            >
              {t('listeningHistory.clearDialog.olderThan3Months')}
            </Button>
            <Divider sx={{ my: 1 }} />
            <Button 
              variant="contained" 
              color="error"
              onClick={() => handleClearHistory()}
              fullWidth
            >
              {t('listeningHistory.clearDialog.clearAll')}
            </Button>
          </Box>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setClearDialogOpen(false)}>{t('common.cancel')}</Button>
        </DialogActions>
      </Dialog>

      {/* Scroll to Top FAB */}
      <Zoom in={showScrollTop}>
        <Fab
          color="primary"
          size="medium"
          onClick={scrollToTop}
          sx={{
            position: 'fixed',
            bottom: { xs: 80, md: 24 },
            right: 24,
            zIndex: 1000,
          }}
          aria-label={t('listeningHistory.actions.scrollToTop')}
        >
          <KeyboardArrowUpIcon />
        </Fab>
      </Zoom>
    </Box>
  );
}
