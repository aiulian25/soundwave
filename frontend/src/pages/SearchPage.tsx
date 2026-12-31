import SearchHighlight from './SearchHighlight';
import { useTrackEdits } from '../hooks/useFavoriteEdits';
import { useState, useEffect, useRef, useMemo } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Box,
  Typography,
  TextField,
  InputAdornment,
  Tabs,
  Tab,
  Card,
  CardContent,
  CardMedia,
  Grid,
  CircularProgress,
  Alert,
  Button,
  Chip,
  IconButton,
  List,
  ListItem,
  ListItemButton,
  ListItemAvatar,
  Avatar,
  ListItemText,
  Paper,
  Popper,
  Fade,
  ClickAwayListener,
  Divider,
} from '@mui/material';
import SearchIcon from '@mui/icons-material/Search';
import PlayArrowIcon from '@mui/icons-material/PlayArrow';
import MusicNoteIcon from '@mui/icons-material/MusicNote';
import PlaylistPlayIcon from '@mui/icons-material/PlaylistPlay';
import YouTubeIcon from '@mui/icons-material/YouTube';
import HistoryIcon from '@mui/icons-material/History';
import TrendingUpIcon from '@mui/icons-material/TrendingUp';
import ClearIcon from '@mui/icons-material/Clear';
import PersonIcon from '@mui/icons-material/Person';
import DownloadIcon from '@mui/icons-material/Download';
import { useTranslation } from 'react-i18next';
import { audioAPI, playlistAPI, channelAPI, artistAPI } from '../api/client';
import ArtistExportPicker from '../components/ArtistExportPicker';
import ScrollToTop from '../components/ScrollToTop';
import TrackActionsMenu from '../components/TrackActionsMenu';
import { NowPlayingBadge } from '../components/NowPlayingIndicator';
import { useIsNowPlaying } from '../context/NowPlayingContext';
import { nowPlayingItemSx, nowPlayingTitleSx } from '../theme/nowPlaying';
import type { Audio, Channel } from '../types';

interface SearchPageProps {
  setCurrentAudio: (audio: Audio, queue?: Audio[]) => void;
}

interface Playlist {
  id: number;
  playlist_id: string;
  title: string;
  channel_name: string;
  thumbnail_url: string;
  item_count: number;
  downloaded_count: number;
}

interface ArtistResult {
  name: string;
  track_count: number;
}

interface QuickSuggestion {
  type: 'artist' | 'song' | 'recent' | 'popular';
  text: string;
  icon: React.ReactNode;
  audio?: Audio;
}

export default function SearchPage({ setCurrentAudio }: SearchPageProps) {
  const navigate = useNavigate();
  const { t } = useTranslation();
  const isNowPlaying = useIsNowPlaying();
  const [query, setQuery] = useState('');
  const [activeTab, setActiveTab] = useState(0);
  const [loading, setLoading] = useState(false);
  const [showSuggestions, setShowSuggestions] = useState(false);
  const [recentSearches, setRecentSearches] = useState<string[]>([]);
  const [selectedSuggestionIndex, setSelectedSuggestionIndex] = useState(-1);
  const popularSearches = useMemo(() => {
    // With Suspense disabled, i18next can return the key while the locale loads.
    const suggestions = t('search.popularSearches', { returnObjects: true });
    return Array.isArray(suggestions) ? suggestions.filter((item): item is string => typeof item === 'string') : [];
  }, [t]);
  
  const searchRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const activeSearch = useRef<AbortController | null>(null);
  const debounce = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const pendingTerm = useRef('');
  const audioPagePending = useRef(false);
  const [loadingMoreAudio, setLoadingMoreAudio] = useState(false);
  
  // Search results
  const [audioResults, setAudioResults] = useState<Audio[]>([]);
  useTrackEdits(update => setAudioResults(rows => rows.map(update)));
  const [playlistResults, setPlaylistResults] = useState<Playlist[]>([]);
  const [channelResults, setChannelResults] = useState<Channel[]>([]);
  const [artistResults, setArtistResults] = useState<ArtistResult[]>([]);
  const [pickedArtist, setPickedArtist] = useState<string | null>(null);
  const [audioTotal, setAudioTotal] = useState(0);
  const [channelTotal, setChannelTotal] = useState(0);
  const [nextAudioPage, setNextAudioPage] = useState<number | null>(null);
  const [nextChannelPage, setNextChannelPage] = useState<number | null>(null);
  const [loadingMoreChannels, setLoadingMoreChannels] = useState(false);
  const [searchFailed, setSearchFailed] = useState(false);
  const searchedTerm = useRef('');
  
  useEffect(() => () => {
    clearTimeout(debounce.current);
    activeSearch.current?.abort();
  }, []);

  // Load recent searches on component mount
  useEffect(() => {
    const stored = localStorage.getItem('soundwave_recent_searches');
    if (stored) {
      setRecentSearches(JSON.parse(stored));
    }
  }, []);
  
  // Save recent search
  const saveRecentSearch = (searchQuery: string) => {
    if (!searchQuery.trim()) return;
    
    const updated = [searchQuery, ...recentSearches.filter(s => s !== searchQuery)].slice(0, 10);
    setRecentSearches(updated);
    localStorage.setItem('soundwave_recent_searches', JSON.stringify(updated));
  };
  
  // Clear all recent searches
  const clearRecentSearches = () => {
    setRecentSearches([]);
    localStorage.removeItem('soundwave_recent_searches');
  };
  
  // Generate smart search suggestions
  const suggestions = useMemo((): QuickSuggestion[] => {
    const result: QuickSuggestion[] = [];
    const queryLower = query.toLowerCase().trim();
    
    if (!queryLower) {
      // Show recent searches when empty
      recentSearches.slice(0, 5).forEach(search => {
        result.push({
          type: 'recent',
          text: search,
          icon: <HistoryIcon fontSize="small" color="action" />
        });
      });
      
      // Add popular searches
      popularSearches.slice(0, 3).forEach(search => {
        result.push({
          type: 'popular',
          text: search,
          icon: <TrendingUpIcon fontSize="small" color="action" />
        });
      });
      
      return result;
    }
    
    // Get unique artists from audio library
    const artists = new Set<string>();
    const matchingSongs: Audio[] = [];
    
    // What the last search found: suggestions never need the whole library.
    audioResults.forEach(audio => {
      if (audio.channel_name) {
        artists.add(audio.channel_name);
      }
      // Check if song title matches
      if (audio.title?.toLowerCase().includes(queryLower)) {
        matchingSongs.push(audio);
      }
    });
    
    // Add matching artists (up to 3)
    const matchingArtists = Array.from(artists)
      .filter(artist => artist.toLowerCase().includes(queryLower))
      .slice(0, 3);
    
    matchingArtists.forEach(artist => {
      result.push({
        type: 'artist',
        text: artist,
        icon: <PersonIcon fontSize="small" color="primary" />
      });
    });
    
    // Add matching songs (up to 3)
    matchingSongs.slice(0, 3).forEach(audio => {
      result.push({
        type: 'song',
        text: audio.title,
        icon: <MusicNoteIcon fontSize="small" color="secondary" />,
        audio
      });
    });
    
    // Add matching recent searches
    recentSearches
      .filter(search => search.toLowerCase().includes(queryLower) && search.toLowerCase() !== queryLower)
      .slice(0, 2)
      .forEach(search => {
        result.push({
          type: 'recent',
          text: search,
          icon: <HistoryIcon fontSize="small" color="action" />
        });
      });
    
    // Add matching popular searches
    popularSearches
      .filter(search => search.toLowerCase().includes(queryLower) && search.toLowerCase() !== queryLower)
      .slice(0, 2)
      .forEach(search => {
        result.push({
          type: 'popular',
          text: search,
          icon: <TrendingUpIcon fontSize="small" color="action" />
        });
      });
    
    return result;
  }, [query, recentSearches, popularSearches, audioResults]);
  
  // Reset selection when suggestions change
  useEffect(() => {
    setSelectedSuggestionIndex(-1);
  }, [suggestions]);
  
  const retireSearch = (term: string) => {
    clearTimeout(debounce.current);
    activeSearch.current?.abort();
    activeSearch.current = null;
    pendingTerm.current = '';
    audioPagePending.current = false;
    setLoadingMoreAudio(false);
    setLoadingMoreChannels(false);
    setLoading(false);
    setPickedArtist(null);
    setSearchFailed(false);
    if (!term || term !== searchedTerm.current) {
      searchedTerm.current = '';
      setArtistResults([]);
      setAudioResults([]);
      setPlaylistResults([]);
      setChannelResults([]);
      setAudioTotal(0);
      setChannelTotal(0);
      setNextAudioPage(null);
      setNextChannelPage(null);
    }
  };

  const editQuery = (value: string) => {
    setQuery(value);
    retireSearch(value.trim());
    if (value.trim()) debounce.current = setTimeout(() => performSearch(value), 500);
  };

  const performSearch = async (searchQuery: string = query) => {
    const term = searchQuery.trim();
    clearTimeout(debounce.current);
    if (term && pendingTerm.current === term) return;
    retireSearch(term);
    if (!term) return;
    pendingTerm.current = term;

    // Save to recent searches
    saveRecentSearch(searchQuery.trim());
    setShowSuggestions(false);
    
    const search = new AbortController();
    activeSearch.current = search;
    const { signal } = search;

    setLoading(true);
    try {
      const [audio, playlists, channels, artists] = await Promise.all([
        audioAPI.list({ q: term, page: 1 }, { signal }),
        playlistAPI.list({ q: term }, { signal }),
        channelAPI.list({ q: term, page: 1 }, { signal }),
        artistAPI.search(term, { signal }),
      ]);

      if (signal.aborted) return;
      searchedTerm.current = term;
      setAudioResults(audio.data.data);
      setAudioTotal(audio.data.count);
      setNextAudioPage(audio.data.next);
      setPlaylistResults(playlists.data.data);
      setChannelResults(channels.data.data);
      setChannelTotal(channels.data.count);
      setNextChannelPage(channels.data.next);
      setArtistResults(artists.data.data);
    } catch (err) {
      if (signal.aborted) return;
      console.error('Search failed:', err);
      setSearchFailed(true);
    } finally {
      if (activeSearch.current === search) {
        pendingTerm.current = '';
        setLoading(false);
      }
    }
  };

  const trackDeleted = (track: Audio) => {
    const term = query.trim();
    if (!activeSearch.current || term !== searchedTerm.current) return;
    // Offset pages shift after deletion. Retire the old cursor even if the refill fails.
    setAudioResults(rows => rows.filter(row => row.id !== track.id));
    setAudioTotal(count => Math.max(0, count - 1));
    setNextAudioPage(null);
    void performSearch(term);
  };

  const loadMoreAudio = async () => {
    if (!activeSearch.current || nextAudioPage === null || audioPagePending.current) return;
    const { signal } = activeSearch.current;
    audioPagePending.current = true;
    setLoadingMoreAudio(true);
    setSearchFailed(false);
    try {
      const response = await audioAPI.list({ q: searchedTerm.current, page: nextAudioPage }, { signal });
      if (signal.aborted) return;
      setAudioResults(shown => {
        const unique = new Map(shown.map(row => [row.id, row]));
        for (const row of response.data.data) unique.set(row.id, row);
        return [...unique.values()];
      });
      setAudioTotal(response.data.count);
      setNextAudioPage(response.data.next);
    } catch (err) {
      if (signal.aborted) return;
      console.error('Loading more results failed:', err);
      setSearchFailed(true);
    } finally {
      if (!signal.aborted) {
        audioPagePending.current = false;
        setLoadingMoreAudio(false);
      }
    }
  };

  const loadMoreChannels = async () => {
    if (!activeSearch.current || nextChannelPage === null || loadingMoreChannels) return;

    // The search these pages belong to: a newer one aborts it, and its answer is then dropped.
    const { signal } = activeSearch.current;
    setLoadingMoreChannels(true);
    try {
      const response = await channelAPI.list({ q: searchedTerm.current, page: nextChannelPage }, { signal });
      if (signal.aborted) return;
      setChannelResults((shown) => [...shown, ...response.data.data]);
      setNextChannelPage(response.data.next);
    } catch (err) {
      if (signal.aborted) return;
      console.error('Loading more channels failed:', err);
      setSearchFailed(true);
    } finally {
      if (!signal.aborted) setLoadingMoreChannels(false);
    }
  };

  const handleSearchSubmit = (searchQuery: string) => {
    setQuery(searchQuery);
    performSearch(searchQuery);
  };
  
  const handleSuggestionClick = (suggestion: QuickSuggestion) => {
    if (suggestion.type === 'song' && suggestion.audio) {
      // Play the song directly with search results as queue
      setCurrentAudio(suggestion.audio, audioResults.length > 0 ? audioResults : [suggestion.audio]);
      setShowSuggestions(false);
      saveRecentSearch(suggestion.text);
    } else {
      // Search for the text
      handleSearchSubmit(suggestion.text);
    }
  };
  
  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (!showSuggestions || suggestions.length === 0) {
      if (e.key === 'Enter') {
        performSearch();
      }
      return;
    }
    
    switch (e.key) {
      case 'ArrowDown':
        e.preventDefault();
        setSelectedSuggestionIndex(prev => 
          prev < suggestions.length - 1 ? prev + 1 : prev
        );
        break;
      case 'ArrowUp':
        e.preventDefault();
        setSelectedSuggestionIndex(prev => prev > 0 ? prev - 1 : -1);
        break;
      case 'Enter':
        e.preventDefault();
        if (selectedSuggestionIndex >= 0 && selectedSuggestionIndex < suggestions.length) {
          handleSuggestionClick(suggestions[selectedSuggestionIndex]);
        } else {
          performSearch();
        }
        break;
      case 'Escape':
        setShowSuggestions(false);
        setSelectedSuggestionIndex(-1);
        break;
    }
  };
  
  const handleInputFocus = () => {
    setShowSuggestions(true);
  };
  
  const handleClickAway = () => {
    setShowSuggestions(false);
    setSelectedSuggestionIndex(-1);
  };

  const formatDuration = (seconds: number) => {
    const mins = Math.floor(seconds / 60);
    const secs = seconds % 60;
    return `${mins}:${secs.toString().padStart(2, '0')}`;
  };

  const totalResults = audioTotal + playlistResults.length + channelTotal;

  return (
    <Box>
      <Typography variant="h5" sx={{ mb: 3, fontWeight: 700, letterSpacing: '-0.02em' }}>
        {t('search.title')}
      </Typography>

      {/* Search Input with Auto-complete */}
      <ClickAwayListener onClickAway={handleClickAway}>
        <Box sx={{ position: 'relative', maxWidth: 800, mb: 3 }}>
          <TextField
            ref={searchRef}
            inputRef={inputRef}
            fullWidth
            value={query}
            onChange={(e) => editQuery(e.target.value)}
            onFocus={handleInputFocus}
            onKeyDown={handleKeyDown}
            placeholder={t('search.placeholder')}
            variant="outlined"
            InputProps={{
              startAdornment: (
                <InputAdornment position="start">
                  <SearchIcon />
                </InputAdornment>
              ),
              endAdornment: query && (
                <InputAdornment position="end">
                  <IconButton aria-label={t('common.clear')}
                    onClick={() => editQuery('')}
                    size="small"
                  >
                    <ClearIcon />
                  </IconButton>
                </InputAdornment>
              ),
            }}
            sx={{
              '& .MuiOutlinedInput-root': {
                borderRadius: '9999px',
                bgcolor: 'rgba(255, 255, 255, 0.05)',
              },
            }}
          />
          
          {/* Auto-complete Dropdown */}
          <Popper
            open={showSuggestions && suggestions.length > 0}
            anchorEl={searchRef.current}
            placement="bottom-start"
            style={{ width: searchRef.current?.offsetWidth, zIndex: 1300 }}
            transition
          >
            {({ TransitionProps }) => (
              <Fade {...TransitionProps} timeout={200}>
                <Paper
                  elevation={8}
                  sx={{
                    mt: 1,
                    maxHeight: 400,
                    overflowY: 'auto',
                    bgcolor: 'background.paper',
                    border: '1px solid',
                    borderColor: 'divider',
                  }}
                >
                  {/* Clear button for recent searches */}
                  {!query.trim() && recentSearches.length > 0 && (
                    <Box sx={{ px: 2, py: 1, display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                      <Typography variant="caption" color="text.secondary" sx={{ display: 'flex', alignItems: 'center', gap: 0.5 }}>
                        <HistoryIcon fontSize="small" />
                        {t('search.suggestions.recentSearches')}
                      </Typography>
                      <Typography
                        variant="caption"
                        color="primary"
                        sx={{ cursor: 'pointer', '&:hover': { textDecoration: 'underline' } }}
                        onClick={(e) => {
                          e.stopPropagation();
                          clearRecentSearches();
                        }}
                      >
                        {t('search.actions.clearAll')}
                      </Typography>
                    </Box>
                  )}
                  
                  {/* Grouped suggestions by type */}
                  {query.trim() && suggestions.some(s => s.type === 'artist') && (
                    <Box sx={{ px: 2, py: 0.5 }}>
                      <Typography variant="caption" color="text.secondary" sx={{ display: 'flex', alignItems: 'center', gap: 0.5 }}>
                        <PersonIcon fontSize="small" />
                        {t('search.suggestions.artists')}
                      </Typography>
                    </Box>
                  )}
                  
                  {suggestions.map((suggestion, index) => {
                    // Add section headers when type changes
                    const prevSuggestion = index > 0 ? suggestions[index - 1] : null;
                    const showSongHeader = query.trim() && suggestion.type === 'song' && prevSuggestion?.type !== 'song';
                    const showRecentHeader = query.trim() && suggestion.type === 'recent' && prevSuggestion?.type !== 'recent';
                    const showPopularHeader = suggestion.type === 'popular' && prevSuggestion?.type !== 'popular';
                    
                    return (
                      <Box key={`suggestion-${index}`}>
                        {showSongHeader && (
                          <>
                            <Divider sx={{ my: 0.5 }} />
                            <Box sx={{ px: 2, py: 0.5 }}>
                              <Typography variant="caption" color="text.secondary" sx={{ display: 'flex', alignItems: 'center', gap: 0.5 }}>
                                <MusicNoteIcon fontSize="small" />
                                {t('search.suggestions.songs')}
                              </Typography>
                            </Box>
                          </>
                        )}
                        {showRecentHeader && (
                          <>
                            <Divider sx={{ my: 0.5 }} />
                            <Box sx={{ px: 2, py: 0.5 }}>
                              <Typography variant="caption" color="text.secondary" sx={{ display: 'flex', alignItems: 'center', gap: 0.5 }}>
                                <HistoryIcon fontSize="small" />
                                {t('search.suggestions.recent')}
                              </Typography>
                            </Box>
                          </>
                        )}
                        {showPopularHeader && (
                          <>
                            <Divider sx={{ my: 0.5 }} />
                            <Box sx={{ px: 2, py: 0.5 }}>
                              <Typography variant="caption" color="text.secondary" sx={{ display: 'flex', alignItems: 'center', gap: 0.5 }}>
                                <TrendingUpIcon fontSize="small" />
                                {t('search.suggestions.popular')}
                              </Typography>
                            </Box>
                          </>
                        )}
                        <ListItemButton
                          onClick={() => handleSuggestionClick(suggestion)}
                          selected={index === selectedSuggestionIndex}
                          sx={{ 
                            py: 1,
                            '&.Mui-selected': {
                              bgcolor: 'action.selected',
                            },
                          }}
                        >
                          <ListItemAvatar sx={{ minWidth: 40 }}>
                            {suggestion.icon}
                          </ListItemAvatar>
                          <ListItemText 
                            primary={<SearchHighlight text={suggestion.text} query={query} />}
                            secondary={suggestion.type === 'song' && suggestion.audio?.channel_name}
                            primaryTypographyProps={{
                              sx: { 
                                fontWeight: index === selectedSuggestionIndex ? 600 : 400,
                                overflow: 'hidden',
                                textOverflow: 'ellipsis',
                                whiteSpace: 'nowrap',
                              }
                            }}
                          />
                          {suggestion.type === 'song' && (
                            <PlayArrowIcon fontSize="small" color="action" sx={{ opacity: 0.5 }} />
                          )}
                        </ListItemButton>
                      </Box>
                    );
                  })}
                  
                  {suggestions.length === 0 && !query.trim() && (
                    <Box sx={{ p: 2, textAlign: 'center' }}>
                      <Typography variant="body2" color="text.secondary">
                        {t('search.suggestions.startTyping')}
                      </Typography>
                    </Box>
                  )}
                </Paper>
              </Fade>
            )}
          </Popper>
        </Box>
      </ClickAwayListener>

      {pickedArtist && <ArtistExportPicker artistName={pickedArtist} onBack={() => setPickedArtist(null)} />}

      {/* Artists whose tracks can be exported together */}
      {query && !pickedArtist && !loading && artistResults.length > 0 && (
        <Box sx={{ mb: 3 }}>
          <Typography variant="subtitle2" color="text.secondary" sx={{ mb: 1 }}>
            {t('bulkExport.artists.heading')}
          </Typography>
          <Paper variant="outlined">
            <List dense disablePadding>
              {artistResults.map((artist) => (
                <ListItem
                  key={artist.name}
                  data-testid="artist-result"
                  secondaryAction={
                    <Button
                      size="small"
                      variant="contained"
                      startIcon={<DownloadIcon />}
                      onClick={() => setPickedArtist(artist.name)}
                    >
                      {t('bulkExport.artists.export')}
                    </Button>
                  }
                >
                  <ListItemAvatar>
                    <Avatar><PersonIcon /></Avatar>
                  </ListItemAvatar>
                  <ListItemText
                    primary={artist.name}
                    secondary={t('bulkExport.artists.trackCount', { count: artist.track_count })}
                    primaryTypographyProps={{ noWrap: true }}
                  />
                </ListItem>
              ))}
            </List>
          </Paper>
        </Box>
      )}

      {/* Results Tabs */}
      {query && !pickedArtist && (
        <>
          <Box sx={{ borderBottom: 1, borderColor: 'divider', mb: 3 }}>
            <Tabs value={activeTab} onChange={(_, val) => setActiveTab(val)}>
              <Tab
                label={t('search.tabs.all', { count: totalResults })}
                sx={{ textTransform: 'none', fontWeight: 600 }}
              />
              <Tab
                label={t('search.tabs.songs', { count: audioTotal })}
                sx={{ textTransform: 'none', fontWeight: 600 }}
              />
              <Tab
                label={t('search.tabs.playlists', { count: playlistResults.length })}
                sx={{ textTransform: 'none', fontWeight: 600 }}
              />
              <Tab
                label={t('search.tabs.channels', { count: channelTotal })}
                sx={{ textTransform: 'none', fontWeight: 600 }}
              />
            </Tabs>
          </Box>

          {searchFailed && <Alert severity="error" sx={{ mb: 2 }}>{t('search.failed')}</Alert>}
          {loading ? (
            <Box sx={{ display: 'flex', justifyContent: 'center', py: 8 }}>
              <CircularProgress />
            </Box>
          ) : totalResults === 0 ? (
            <Box sx={{ textAlign: 'center', py: 8, display: searchFailed ? 'none' : 'block' }}>
              <SearchIcon sx={{ fontSize: 64, color: 'text.secondary', opacity: 0.3, mb: 2 }} />
              <Typography variant="h6" color="text.secondary">
                {t('search.noResults.title')}
              </Typography>
              <Typography variant="body2" color="text.secondary" sx={{ mt: 1 }}>
                {t('search.noResults.description')}
              </Typography>
            </Box>
          ) : (
            <Box>
              {/* All Tab */}
              {activeTab === 0 && (
                <Box>
                  {audioResults.length > 0 && (
                    <Box sx={{ mb: 4 }}>
                      <Typography variant="h6" sx={{ mb: 2, fontWeight: 600, display: 'flex', alignItems: 'center', gap: 1 }}>
                        <MusicNoteIcon /> {t('search.sections.songs')}
                      </Typography>
                      <List>
                        {audioResults.slice(0, 5).map((audio) => (
                          <ListItem
                            key={audio.id}
                            disablePadding
                            secondaryAction={
                              <Box sx={{ display: 'flex', gap: 0.5 }}>
                                <IconButton aria-label={t('player.a11y.play')}
                                  edge="end"
                                  onClick={() => setCurrentAudio(audio, audioResults)}
                                  disabled={!audio.file_path}
                                  sx={{ color: 'primary.main' }}
                                >
                                  <PlayArrowIcon />
                                </IconButton>
                                <TrackActionsMenu 
                                  track={audio}
                                  onTrackUpdate={(updatedTrack) => {
                                    setAudioResults(prev => prev.map(a => a.id === updatedTrack.id ? updatedTrack : a));
                                  }}
                                  onTrackDeleted={trackDeleted}
                                />
                              </Box>
                            }
                          >
                            <ListItemButton
                              onClick={() => setCurrentAudio(audio, audioResults)}
                              disabled={!audio.file_path}
                              sx={isNowPlaying(audio.youtube_id) ? nowPlayingItemSx : undefined}
                            >
                              <ListItemAvatar sx={{ position: 'relative' }}>
                                <Avatar
                                  src={audio.thumbnail_url}
                                  variant="rounded"
                                  sx={{ width: 56, height: 56 }}
                                >
                                  <MusicNoteIcon />
                                </Avatar>
                                {isNowPlaying(audio.youtube_id) && <NowPlayingBadge />}
                              </ListItemAvatar>
                              <ListItemText
                                primary={audio.title}
                                secondary={`${audio.channel_name} • ${formatDuration(audio.duration)}`}
                                primaryTypographyProps={{ fontWeight: 500, ...(isNowPlaying(audio.youtube_id) && nowPlayingTitleSx) }}
                              />
                              {!audio.file_path && (
                                <Chip label={t('search.status.notDownloaded')} size="small" color="warning" sx={{ mr: 2 }} />
                              )}
                            </ListItemButton>
                          </ListItem>
                        ))}
                      </List>
                    </Box>
                  )}

                  {playlistResults.length > 0 && (
                    <Box sx={{ mb: 4 }}>
                      <Typography variant="h6" sx={{ mb: 2, fontWeight: 600, display: 'flex', alignItems: 'center', gap: 1 }}>
                        <PlaylistPlayIcon /> {t('search.sections.playlists')}
                      </Typography>
                      <Grid container spacing={2}>
                        {playlistResults.slice(0, 4).map((playlist) => (
                          <Grid item xs={12} sm={6} md={3} key={playlist.id}>
                            <Card
                              onClick={() => navigate(`/playlists/${playlist.playlist_id}`)}
                              sx={{
                                cursor: 'pointer',
                                transition: 'transform 0.2s',
                                '&:hover': { transform: 'translateY(-4px)' },
                              }}
                            >
                              <CardMedia
                                component="img"
                                height="160"
                                image={playlist.thumbnail_url}
                                alt={playlist.title}
                              />
                              <CardContent>
                                <Typography variant="body2" fontWeight={600} noWrap>
                                  {playlist.title}
                                </Typography>
                                <Typography variant="caption" color="text.secondary" noWrap>
                                  {t('search.libraryTrackCount', { downloaded: playlist.downloaded_count, total: playlist.item_count })}
                                </Typography>
                              </CardContent>
                            </Card>
                          </Grid>
                        ))}
                      </Grid>
                    </Box>
                  )}

                  {channelResults.length > 0 && (
                    <Box sx={{ mb: 4 }}>
                      <Typography variant="h6" sx={{ mb: 2, fontWeight: 600, display: 'flex', alignItems: 'center', gap: 1 }}>
                        <YouTubeIcon /> {t('search.sections.channels')}
                      </Typography>
                      <List>
                        {channelResults.slice(0, 5).map((channel) => (
                          <ListItem key={channel.id} disablePadding>
                            <ListItemButton onClick={() => navigate(`/channels/${channel.channel_id}`)}>
                              <ListItemAvatar>
                                <Avatar src={channel.channel_thumbnail || undefined}>
                                  <YouTubeIcon />
                                </Avatar>
                              </ListItemAvatar>
                              <ListItemText
                                primary={channel.channel_name}
                                secondary={channel.subscribed ? t('search.status.subscribed') : t('search.status.notSubscribed')}
                                primaryTypographyProps={{ fontWeight: 500 }}
                              />
                            </ListItemButton>
                          </ListItem>
                        ))}
                      </List>
                    </Box>
                  )}
                </Box>
              )}

              {/* Songs Tab */}
              {activeTab === 1 && (
                <List>
                  {audioResults.map((audio) => (
                    <ListItem
                      key={audio.id}
                      disablePadding
                      secondaryAction={
                        <Box sx={{ display: 'flex', gap: 0.5 }}>
                          <IconButton aria-label={t('player.a11y.play')}
                            edge="end"
                            onClick={() => setCurrentAudio(audio, audioResults)}
                            disabled={!audio.file_path}
                            sx={{ color: 'primary.main' }}
                          >
                            <PlayArrowIcon />
                          </IconButton>
                          <TrackActionsMenu 
                            track={audio}
                            onTrackUpdate={(updatedTrack) => {
                              setAudioResults(prev => prev.map(a => a.id === updatedTrack.id ? updatedTrack : a));
                            }}
                            onTrackDeleted={trackDeleted}
                          />
                        </Box>
                      }
                    >
                      <ListItemButton
                        onClick={() => setCurrentAudio(audio, audioResults)}
                        disabled={!audio.file_path}
                        sx={isNowPlaying(audio.youtube_id) ? nowPlayingItemSx : undefined}
                      >
                        <ListItemAvatar sx={{ position: 'relative' }}>
                          <Avatar
                            src={audio.thumbnail_url}
                            variant="rounded"
                            sx={{ width: 56, height: 56 }}
                          >
                            <MusicNoteIcon />
                          </Avatar>
                          {isNowPlaying(audio.youtube_id) && <NowPlayingBadge />}
                        </ListItemAvatar>
                        <ListItemText
                          primary={audio.title}
                          secondary={`${audio.channel_name} • ${formatDuration(audio.duration)}`}
                          primaryTypographyProps={{ fontWeight: 500, ...(isNowPlaying(audio.youtube_id) && nowPlayingTitleSx) }}
                        />
                        {!audio.file_path && (
                          <Chip label={t('search.status.notDownloaded')} size="small" color="warning" sx={{ mr: 2 }} />
                        )}
                      </ListItemButton>
                    </ListItem>
                  ))}
                  {nextAudioPage !== null && (
                    <Box sx={{ display: 'flex', justifyContent: 'center', py: 2 }}>
                      <Button variant="outlined" onClick={loadMoreAudio} disabled={loadingMoreAudio}>{t('search.loadMore')}</Button>
                    </Box>
                  )}
                </List>
              )}

              {/* Playlists Tab */}
              {activeTab === 2 && (
                <Grid container spacing={2}>
                  {playlistResults.map((playlist) => (
                    <Grid item xs={12} sm={6} md={3} key={playlist.id}>
                      <Card
                        onClick={() => navigate(`/playlists/${playlist.playlist_id}`)}
                        sx={{
                          cursor: 'pointer',
                          transition: 'transform 0.2s',
                          '&:hover': { transform: 'translateY(-4px)' },
                        }}
                      >
                        <CardMedia
                          component="img"
                          height="160"
                          image={playlist.thumbnail_url}
                          alt={playlist.title}
                        />
                        <CardContent>
                          <Typography variant="body2" fontWeight={600} noWrap>
                            {playlist.title}
                          </Typography>
                          <Typography variant="caption" color="text.secondary" noWrap>
                            {playlist.channel_name}
                          </Typography>
                          <Typography variant="caption" color="text.secondary" display="block">
                            {t('search.libraryTrackCount', { downloaded: playlist.downloaded_count, total: playlist.item_count })}
                          </Typography>
                        </CardContent>
                      </Card>
                    </Grid>
                  ))}
                </Grid>
              )}

              {/* Channels Tab */}
              {activeTab === 3 && (
                <List>
                  {channelResults.map((channel) => (
                    <ListItem key={channel.id} disablePadding>
                      <ListItemButton onClick={() => navigate(`/channels/${channel.channel_id}`)}>
                        <ListItemAvatar>
                          <Avatar src={channel.channel_thumbnail || undefined} sx={{ width: 56, height: 56 }}>
                            <YouTubeIcon />
                          </Avatar>
                        </ListItemAvatar>
                        <ListItemText
                          primary={channel.channel_name}
                          secondary={channel.subscribed ? t('search.status.subscribed') : t('search.status.notSubscribed')}
                          primaryTypographyProps={{ fontWeight: 500, fontSize: '1rem' }}
                        />
                        {channel.subscribed && (
                          <Chip label={t('search.status.subscribed')} size="small" color="success" />
                        )}
                      </ListItemButton>
                    </ListItem>
                  ))}
                  {nextChannelPage !== null && (
                    <Box sx={{ display: 'flex', justifyContent: 'center', py: 2 }}>
                      <Button variant="outlined" onClick={loadMoreChannels} disabled={loadingMoreChannels}>
                        {t('search.loadMore')}
                      </Button>
                    </Box>
                  )}
                </List>
              )}
            </Box>
          )}
        </>
      )}

      {/* Empty State */}
      {!query && (
        <Box sx={{ textAlign: 'center', py: 8 }}>
          <SearchIcon sx={{ fontSize: 80, color: 'text.secondary', opacity: 0.3, mb: 2 }} />
          <Typography variant="h6" color="text.secondary" gutterBottom>
            {t('search.empty.title')}
          </Typography>
          <Typography variant="body2" color="text.secondary">
            {t('search.empty.description')}
          </Typography>
        </Box>
      )}
      
      <ScrollToTop />
    </Box>
  );
}
