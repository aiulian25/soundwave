import axios from 'axios';

// Get CSRF token from cookie
function getCookie(name: string): string | null {
  const value = `; ${document.cookie}`;
  const parts = value.split(`; ${name}=`);
  if (parts.length === 2) return parts.pop()?.split(';').shift() || null;
  return null;
}

export function getCsrfToken(): string | null {
  return getCookie('csrftoken');
}

const api = axios.create({
  baseURL: '/api',
  headers: {
    'Content-Type': 'application/json',
  },
  withCredentials: true, // Send cookies with requests
});

let csrfBootstrapped = false;
let authEventsEnabled = false;

export function setAuthEventsEnabled(enabled: boolean): void {
  authEventsEnabled = enabled;
}

export async function ensureCsrfCookie(signal?: AbortSignal): Promise<void> {
  if (csrfBootstrapped && getCsrfToken()) {
    return;
  }

  try {
    await api.get('/user/csrf/', { signal });
    csrfBootstrapped = true;
  } catch {
    // Best-effort; requests may still succeed if cookie already exists.
  }
}

// Add CSRF token to unsafe requests
api.interceptors.request.use((config) => {
  // Add CSRF token for unsafe methods
  if (config.method && !['get', 'head', 'options'].includes(config.method.toLowerCase())) {
    const csrfToken = getCookie('csrftoken');
    if (csrfToken) {
      config.headers['X-CSRFToken'] = csrfToken;
    }
  }
  
  return config;
});

// Handle authentication expiry/invalid for cookie-session and token clients
api.interceptors.response.use(
  (response) => response,
  (error) => {
    const status = error.response?.status;
    const errorMessage = error.response?.data?.detail || error.response?.data?.error || '';
    const requestUrl = error.config?.url || '';
    
    // Don't emit global auth events for login endpoint failures
    if (requestUrl.includes('/user/login/')) {
      return Promise.reject(error);
    }

    // Only emit global auth-required events once we know this browser session
    // has been authenticated at least once in the current app lifecycle.
    if (authEventsEnabled && (status === 401 || status === 403)) {
      if (
        errorMessage.includes('expired') ||
        errorMessage.includes('Invalid token')
      ) {
        // Dispatch custom event for app to handle logout
        window.dispatchEvent(new CustomEvent('auth-required', {
          detail: { message: 'Your session has expired. Please log in again.' }
        }));
      }
    }
    return Promise.reject(error);
  }
);

export default api;

// App version / self-hosted update check
export const versionAPI = {
  getInfo: () => api.get('/version/'),
};

// Audio API
export const audioAPI = {
  list: (params?: any, config?: { signal?: AbortSignal }) => api.get('/audio/list/', { params, ...config }),
  get: (youtubeId: string, signal?: AbortSignal) => api.get(`/audio/${youtubeId}/`, { signal }),
  delete: (youtubeId: string) => api.delete(`/audio/${youtubeId}/`),
  download: (youtubeId: string) => api.post(`/audio/${youtubeId}/`, { action: 'download' }),
  toggleFavorite: (youtubeId: string) => api.post(`/audio/${youtubeId}/`, { action: 'toggle_favorite' }),
  setRating: (youtubeId: string, rating: number) => api.post(`/audio/${youtubeId}/`, { action: 'set_rating', rating }),
  downloadFile: async (youtubeId: string, signal?: AbortSignal) => {
    await ensureCsrfCookie(signal);
    // The best-effort cookie check also catches cancellation.
    signal?.throwIfAborted();
    const response = await fetch(`/api/audio/${youtubeId}/download/`, {
      credentials: 'include',
      signal,
    });
    if (!response.ok) throw Object.assign(new Error('Download failed'), { status: response.status });
    const blob = await response.blob();
    return blob;
  },
  getPlayer: (youtubeId: string) => api.get(`/audio/${youtubeId}/player/`),
  updateProgress: (youtubeId: string, data: any) => api.post(`/audio/${youtubeId}/progress/`, data),
  // Lyrics endpoints
  getLyrics: (youtubeId: string, signal?: AbortSignal) => api.get(`/audio/${youtubeId}/lyrics/`, { signal }),
  fetchLyrics: (youtubeId: string, force?: boolean) => api.post(`/audio/${youtubeId}/lyrics/fetch/`, { force }),
  updateLyrics: (youtubeId: string, data: any) => api.put(`/audio/${youtubeId}/lyrics/`, data),
  saveLyricsTiming: (youtubeId: string, data: { synced_lyrics: string; base_revision: string }, signal?: AbortSignal) =>
    api.post(`/audio/${youtubeId}/lyrics/timing/`, data, { signal }),
  deleteLyrics: (youtubeId: string, signal?: AbortSignal) => api.delete(`/audio/${youtubeId}/lyrics/`, { signal }),
  uploadLrcFile: (youtubeId: string, file: File, signal?: AbortSignal) => {
    const formData = new FormData();
    formData.append('lrc_file', file);
    return api.post(`/audio/${youtubeId}/lyrics/upload/`, formData, {
      signal,
      headers: { 'Content-Type': 'multipart/form-data' },
    });
  },
  fetchBatchLyrics: (youtubeIds: string[]) => api.post('/audio/lyrics/fetch_batch/', { youtube_ids: youtubeIds }),
  fetchAllMissingLyrics: (limit?: number) => api.post('/audio/lyrics/fetch_all_missing/', { limit }),
  getLyricsStats: () => api.get('/audio/lyrics/stats/'),
  // Recommendations endpoints
  getRecommendations: (youtubeId: string) => api.get(`/audio/${youtubeId}/recommendations/`),
  getSimilarTracks: (youtubeId: string) => api.get(`/audio/${youtubeId}/similar/`),
  // Split a long mix into segments (F3)
  splitTrack: (youtubeId: string) => api.post(`/audio/${youtubeId}/split/`),
  getSegments: (youtubeId: string) => api.get(`/audio/${youtubeId}/segments/`),
  // Metadata endpoints
  searchMetadata: (youtubeId: string, params?: { title?: string; artist?: string }) => 
    api.get(`/audio/${youtubeId}/metadata/search/`, { params }),
  applyMetadata: (youtubeId: string, data: any) => 
    api.post(`/audio/${youtubeId}/metadata/apply/`, data),
  autoFetchMetadata: (youtubeId: string) => 
    api.post(`/audio/${youtubeId}/metadata/auto/`),
};

// Channel API
export const channelAPI = {
  list: (params?: any, config?: { signal?: AbortSignal }) => api.get('/channel/', { params, ...config }),
  get: (channelId: string, { signal, ...params }: { page?: number; highlight?: string | null; signal?: AbortSignal } = {}) =>
    api.get(`/channel/${channelId}/`, { params, signal }),
  subscribe: (data: any) => api.post('/channel/', data),
  unsubscribe: (channelId: string) => api.delete(`/channel/${channelId}/`),
  updateSyncDepth: (channelId: string, syncDepth: number) =>
    api.patch(`/channel/${channelId}/`, { sync_depth: syncDepth }),
  sync: (channelId: string) => api.post(`/channel/${channelId}/sync/`),
  resume: (channelId: string) => api.post(`/channel/${channelId}/resume/`),
};

// What became of an accepted request to subscribe to a channel or playlist
export const subscriptionAPI = {
  state: (requestId: string) => api.get(`/subscription-requests/${requestId}/`),
};

// Playlist API
export const playlistAPI = {
  list: (params?: any, config?: { signal?: AbortSignal }) => api.get('/playlist/', { params, ...config }),
  get: (playlistId: string) => api.get(`/playlist/${playlistId}/`),
  create: (data: any) => api.post('/playlist/', data),
  delete: (playlistId: string) => api.delete(`/playlist/${playlistId}/`),
  download: (playlistId: string) => api.post(`/playlist/${playlistId}/`, { action: 'download' }),
  forceRecheck: (playlistId: string) => api.post(`/playlist/${playlistId}/`, { action: 'force_recheck' }),
  // Item management
  getItems: (playlistId: string, params?: any, config?: { signal?: AbortSignal }) =>
    api.get(`/playlist/${playlistId}/items/`, { params, ...config }),
  addItem: (playlistId: string, youtubeId: string) => api.post(`/playlist/${playlistId}/items/`, { youtube_id: youtubeId }),
  removeItem: (playlistId: string, youtubeId: string) => api.delete(`/playlist/${playlistId}/items/`, { data: { youtube_id: youtubeId } }),
  // Find playlists containing a track
  findContaining: (youtubeId: string) => api.get(`/playlist/containing/${youtubeId}/`),
  // Export the whole playlist as a single ZIP
  export: (
    playlistId: string,
    data: { format: string; quality?: string; embed_lyrics?: boolean; embed_artwork?: boolean },
    signal?: AbortSignal,
  ) => api.post(`/playlist/${playlistId}/export/`, data, { responseType: 'blob', signal }),
};

// Background playlist exports
export const exportJobAPI = {
  list: (playlistId: string) => api.get('/export-jobs/', { params: { playlist: playlistId } }),
  get: (jobId: string) => api.get(`/export-jobs/${jobId}/`),
  cancel: (jobId: string) => api.delete(`/export-jobs/${jobId}/`),
  downloadUrl: (jobId: string) => `/api/export-jobs/${jobId}/download/`,
};

export const artistAPI = {
  search: (term: string, config?: { signal?: AbortSignal }) => api.get('/audio/artists/', { params: { q: term }, ...config }),
  tracks: (name: string, page = 1, signal?: AbortSignal) =>
    api.get('/audio/artists/tracks/', { params: { name, page }, signal }),
};

// Smart Playlist API
export const smartPlaylistAPI = {
  // List all smart playlists
  list: () => api.get('/playlist/smart/'),
  
  // Get smart playlist details
  get: (playlistId: number) => api.get(`/playlist/smart/${playlistId}/`),
  getWithTracks: (playlistId: number) => api.get(`/playlist/smart/${playlistId}/`, { params: { include_tracks: 'true' } }),
  
  // Get tracks for a smart playlist (paginated)
  getTracks: (playlistId: number, params?: { page?: number; page_size?: number; seed?: number }, config?: { signal?: AbortSignal }) =>
    api.get(`/playlist/smart/${playlistId}/tracks/`, { params, ...config }),
  
  // Create a new smart playlist
  create: (data: {
    name: string;
    description?: string;
    icon?: string;
    color?: string;
    match_mode?: 'all' | 'any';
    order_by?: string;
    limit?: number | null;
    rules?: Array<{
      field: string;
      operator: string;
      value?: string;
      value_2?: string;
    }>;
  }) => api.post('/playlist/smart/', data),
  
  // Update a smart playlist
  update: (playlistId: number, data: any) => api.put(`/playlist/smart/${playlistId}/`, data),
  
  // Delete a smart playlist
  delete: (playlistId: number) => api.delete(`/playlist/smart/${playlistId}/`),
  
  // Get available choices for rules
  getChoices: () => api.get('/playlist/smart/choices/'),
  
  // Preview matching tracks without saving
  preview: (data: {
    rules: Array<{
      field: string;
      operator: string;
      value?: string;
      value_2?: string;
    }>;
    match_mode?: 'all' | 'any';
    order_by?: string;
    limit?: number | null;
  }) => api.post('/playlist/smart/preview/', data),
  
  // Manage rules for a smart playlist
  getRules: (playlistId: number) => api.get(`/playlist/smart/${playlistId}/rules/`),
  addRule: (playlistId: number, rule: { field: string; operator: string; value?: string; value_2?: string }) =>
    api.post(`/playlist/smart/${playlistId}/rules/`, rule),
  setRules: (playlistId: number, rules: Array<{ field: string; operator: string; value?: string; value_2?: string }>) =>
    api.put(`/playlist/smart/${playlistId}/rules/`, { rules }),
};

// Download API
function failedDownloadAction(path: string) {
  return async (...args: [id?: number]) => {
    // An explicitly supplied undefined would also serialize as a bulk request.
    if (args.length === 0) return api.post(path, {});
    const [id] = args;
    if (typeof id !== 'number' || !Number.isSafeInteger(id) || id < 1) {
      throw new RangeError('Expected a positive integer download ID');
    }
    return api.post(path, { id });
  };
}

export const downloadAPI = {
  list: (filter?: string, offset?: number) => api.get('/download/', { params: { filter, offset } }),
  add: (data: any) => api.post('/download/', data),
  clear: (filter?: string) => api.delete('/download/', { params: { filter } }),
  status: () => api.get('/download/status/'),
  cookieHealth: () => api.get('/download/cookie-health/'),
  retry: failedDownloadAction('/download/retry/'),
  ignore: failedDownloadAction('/download/ignore/'),
};

// Stats API
export const statsAPI = {
  audio: () => api.get('/stats/audio/'),
  channel: () => api.get('/stats/channel/'),
  download: () => api.get('/stats/download/'),
  // Analytics endpoints
  insights: (days?: number) => api.get('/stats/insights/', { params: days ? { days } : {} }),
  recordListening: (data: { youtube_id: string; duration_listened: number; completed: boolean; event_id: string; occurred_at: string }) => 
    api.post('/stats/record/', data),
  history: (params?: { page?: number; page_size?: number; date?: string }) => 
    api.get('/stats/history/', { params }),
  clearHistory: (days?: number) => 
    api.delete('/stats/history/', { params: days ? { days } : {} }),
  onThisDay: () => api.get('/stats/on-this-day/'),
  // Achievements
  achievements: (params?: { progress?: boolean; unseen?: boolean }) => 
    api.get('/stats/achievements/', { params }),
  checkAchievements: () => api.post('/stats/achievements/'),
  markAchievementsSeen: (ids?: number[]) => 
    api.patch('/stats/achievements/', ids ? { ids } : { all: true }),
  // Streaks
  streak: () => api.get('/stats/streak/'),
  // Yearly Wrapped
  yearlyWrapped: (year?: number) => 
    api.get('/stats/wrapped/', { params: year ? { year } : {} }),
  // Homepage data
  homepage: () => api.get('/stats/homepage/'),
  clearContinueListening: () => api.delete('/stats/homepage/'),
};

// User API
export const userAPI = {
  login: (data: any, signal?: AbortSignal) => api.post('/user/login/', data, { signal }),
  logout: (signal?: AbortSignal) => api.post('/user/logout/', undefined, { signal }),
  account: () => api.get('/user/account/'),
  changePassword: (data: { current_password: string; new_password: string }) =>
    api.post('/user/change-password/', data),
  confirmEmail: (token: string) => api.post('/user/email/confirm/', { token }),
  config: () => api.get('/user/config/'),
  updateConfig: (data: any) => api.post('/user/config/', data),
  // Passkeys
  passkeyAvailability: () => api.post('/user/passkeys/availability/'),
  passkeyLoginOptions: () => api.post('/user/passkeys/login/options/'),
  passkeyLogin: (data: { credential: unknown }, signal?: AbortSignal) =>
    api.post('/user/passkeys/login/', data, { signal }),
  passkeys: () => api.get('/user/passkeys/'),
  passkeyEnrolOptions: (data: { password: string; two_factor_code: string }) =>
    api.post('/user/passkeys/options/', data),
  passkeyEnrol: (data: { credential: unknown; name: string }) => api.post('/user/passkeys/', data),
  passkeyRemove: (passkeyId: number) => api.delete(`/user/passkeys/${passkeyId}/`),
  // Two-Factor Authentication
  twoFactorStatus: () => api.get('/user/2fa/status/'),
  twoFactorSetup: (data: { password: string }) => api.post('/user/2fa/setup/', data),
  twoFactorVerify: (data: { code: string }) => api.post('/user/2fa/verify/', data),
  twoFactorDisable: (data: { code: string }) => api.post('/user/2fa/disable/', data),
  twoFactorRegenerateCodes: (data: { code: string }) => api.post('/user/2fa/regenerate-codes/', data),
  twoFactorDownloadCodes: () => api.get('/user/2fa/download-codes/', { responseType: 'blob' }),
  // API Keys (for widget/external access)
  listApiKeys: () => api.get('/user/api-keys/'),
  createApiKey: (data: { 
    name?: string; 
    permission?: 'read' | 'write' | 'admin';
    scope_stats?: boolean;
    scope_audio?: boolean;
    scope_channels?: boolean;
    scope_playlists?: boolean;
    scope_downloads?: boolean;
    expires_in_days?: number;
  }) => api.post('/user/api-keys/', data),
  getApiKey: (keyId: number) => api.get(`/user/api-keys/${keyId}/`),
  updateApiKey: (keyId: number, data: {
    name?: string;
    is_active?: boolean;
    permission?: string;
    scope_stats?: boolean;
    scope_audio?: boolean;
    scope_channels?: boolean;
    scope_playlists?: boolean;
    scope_downloads?: boolean;
  }) => api.patch(`/user/api-keys/${keyId}/`, data),
  deleteApiKey: (keyId: number) => api.delete(`/user/api-keys/${keyId}/`),
};

/** A lost response can leave a retry with no session. CSRF errors are not proof of logout. */
export async function confirmLogout(signal: AbortSignal): Promise<boolean> {
  try {
    const response = await userAPI.logout(signal);
    return response.status === 200 && response.data?.message === 'Logged out successfully';
  } catch (error) {
    return axios.isAxiosError(error) && error.response?.status === 401
      && error.response.data?.detail === 'Authentication credentials were not provided.';
  }
}

// App Settings API
export const settingsAPI = {
  config: () => api.get('/appsettings/config/'),
  backup: () => api.get('/appsettings/backup/'),
  createBackup: () => api.post<Blob>('/appsettings/backup/', undefined, { responseType: 'blob' }),
  restorePreview: (file: File) => api.post('/appsettings/restore/?dry_run=1&recover_legacy=1', file),
  restore: (file: File) => api.post('/appsettings/restore/?recover_legacy=1', file),
};

// Playback Sync API - Cross-device playback continuity
export const playbackSyncAPI = {
  // Get the user's last playback session
  getSession: (signal?: AbortSignal) => api.get('/playback-sync/', { signal }),
  
  // Check if user has an active session (lightweight)
  checkStatus: () => api.get('/playback-sync/status/'),
  
  // Update/save current playback state
  syncPlayback: (data: {
    youtube_id: string;
    position: number;
    duration?: number;
    is_playing?: boolean;
    volume?: number;
    queue_youtube_ids?: string[];
    queue_index?: number;
    device_id?: string;
    device_name?: string;
  }, signal?: AbortSignal) => api.post('/playback-sync/', data, { signal }),
  
  // The saved queue as tracks, in order, with the current track's index
  getQueue: (signal?: AbortSignal) => api.get('/playback-sync/queue/', { signal }),

  // Clear the playback session
  clearSession: (signal?: AbortSignal) => api.delete('/playback-sync/', { signal }),
};

// Smart Radio / Auto-DJ API
export const radioAPI = {
  // Start a new radio session
  start: (data: {
    mode: 'track' | 'artist' | 'favorites' | 'discovery' | 'recent' | 'sonic' | 'autodj';
    seed_youtube_id?: string;
    seed_channel_id?: string;
    variety_level?: number;
    curve?: 'focus' | 'party' | 'winddown';
  }) => api.post('/radio/start/', data),
  
  // Stop the current radio session
  stop: () => api.post('/radio/stop/'),
  
  // Get radio status
  status: () => api.get('/radio/status/'),
  
  // Get next track
  next: () => api.get('/radio/next/'),
  
  // Report a skip (for learning)
  skip: (data: {
    youtube_id: string;
    listen_duration?: number;
    track_duration?: number;
  }) => api.post('/radio/skip/', data),
  
  // Report positive feedback (played through, liked, repeated)
  like: (data: {
    youtube_id: string;
    feedback_type?: 'played' | 'liked' | 'repeated';
    listen_duration?: number;
    track_duration?: number;
  }) => api.post('/radio/like/', data),
  
  // Get/update radio settings
  getSettings: () => api.get('/radio/settings/'),
  updateSettings: (data: {
    variety_level?: number;
    max_history_size?: number;
    reset_learning?: boolean;
  }) => api.post('/radio/settings/', data),
};
