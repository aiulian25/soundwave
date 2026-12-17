/**
 * Service Worker Registration and PWA Utilities
 */

export interface BeforeInstallPromptEvent extends Event {
  readonly platforms: string[];
  readonly userChoice: Promise<{
    outcome: 'accepted' | 'dismissed';
    platform: string;
  }>;
  prompt(): Promise<void>;
}

const WORKER_REPLY_TIMEOUT_MS = 1500;
// A single large track can take minutes on a slow link; this bounds silence, not the whole fill.
const PLAYLIST_FILL_SILENCE_TIMEOUT_MS = 5 * 60 * 1000;
// Same ownership rules as the standalone public/service-worker.js. The page
// must also be able to clear its caches without an installed worker.
const isShellCache = (name: string) => /^soundwave-v\d+$/.test(name);
const isAccountCache = (name: string) => /^soundwave-(?:api|audio|stream|images)-v\d+$/.test(name);
const isSoundWaveCache = (name: string) => isShellCache(name) || isAccountCache(name);

// A previous worker can still control an updated page. Its account clear
// matched this wider prefix, even for caches it did not own.
const conflictsWithLegacyClear = (name: string) =>
  /^soundwave-(?:api|audio|stream|images)-/.test(name) && !isAccountCache(name);

class PWAManager {
  private deferredPrompt: BeforeInstallPromptEvent | null = null;
  private isInstalled = false;
  private isOnline = navigator.onLine;
  private listeners: Map<string, Set<Function>> = new Map();
  private registration: ServiceWorkerRegistration | null = null;

  constructor() {
    this.init();
  }

  private init() {
    console.log('[PWA] Initializing PWAManager...');
    console.log('[PWA] Protocol:', window.location.protocol);
    console.log('[PWA] Hostname:', window.location.hostname);
    console.log('[PWA] Secure context:', window.isSecureContext);
    console.log('[PWA] Service Worker support:', 'serviceWorker' in navigator);
    
    // Check if already installed
    const installed = this.checkIfInstalled();
    console.log('[PWA] Already installed:', installed);

    // Check if prompt was captured early (before React loaded)
    if ((window as any).deferredPWAPrompt) {
      this.deferredPrompt = (window as any).deferredPWAPrompt as BeforeInstallPromptEvent;
      console.log('[PWA] Using early-captured install prompt');
      // Emit after a tick to allow listeners to be set up
      setTimeout(() => this.emit('canInstall', true), 0);
    } else {
      console.log('[PWA] No early-captured install prompt found');
    }

    // Listen for install prompt (in case it fires after React loads)
    window.addEventListener('beforeinstallprompt', (e) => {
      e.preventDefault();
      this.deferredPrompt = e as BeforeInstallPromptEvent;
      console.log('[PWA] Install prompt captured in React');
      this.emit('canInstall', true);
    });

    // Listen for custom event from early capture
    window.addEventListener('pwa-install-available', () => {
      if ((window as any).deferredPWAPrompt && !this.deferredPrompt) {
        this.deferredPrompt = (window as any).deferredPWAPrompt as BeforeInstallPromptEvent;
        console.log('[PWA] Install prompt received via custom event');
        this.emit('canInstall', true);
      }
    });

    // Listen for app installed
    window.addEventListener('appinstalled', () => {
      this.isInstalled = true;
      this.deferredPrompt = null;
      this.emit('installed', true);
    });

    // Listen for online/offline
    window.addEventListener('online', () => {
      this.isOnline = true;
      this.emit('online', true);
    });

    window.addEventListener('offline', () => {
      this.isOnline = false;
      this.emit('offline', true);
    });

    // Listen for service worker updates
    if ('serviceWorker' in navigator) {
      navigator.serviceWorker.addEventListener('controllerchange', () => {
        this.emit('update', true);
      });
    }
  }

  private checkIfInstalled() {
    // Check if running in standalone mode
    if (window.matchMedia('(display-mode: standalone)').matches) {
      this.isInstalled = true;
      return true;
    }

    // Check iOS
    if ((navigator as any).standalone === true) {
      this.isInstalled = true;
      return true;
    }

    return false;
  }

  /**
   * Register service worker
   */
  async registerServiceWorker(): Promise<ServiceWorkerRegistration | null> {
    if (!('serviceWorker' in navigator)) {
      console.warn('[PWA] Service Worker not supported');
      return null;
    }

    // Check if we're in a secure context
    if (!window.isSecureContext) {
      console.warn('[PWA] Not in a secure context (HTTPS required)');
      return null;
    }

    try {
      this.registration = await navigator.serviceWorker.register('/service-worker.js', {
        scope: '/',
      });

      console.log('[PWA] Service Worker registered:', this.registration);
      console.log('[PWA] SW State:', this.registration.active?.state || 'no active worker');

      // When the new SW takes over (skipWaiting + clients.claim), log it.
      // We intentionally do NOT auto-reload here — the new SW immediately
      // controls the page via clients.claim() so future fetches use the new
      // caching strategy. A hard reload would interrupt audio playback.
      navigator.serviceWorker.addEventListener('controllerchange', () => {
        console.log('[PWA] New service worker is now active.');
        this.emit('update', true);
      });

      // Check for updates
      this.registration.addEventListener('updatefound', () => {
        console.log('[PWA] Update found! Installing new service worker...');
        const newWorker = this.registration!.installing;
        if (newWorker) {
          newWorker.addEventListener('statechange', () => {
            console.log('[PWA] New worker state:', newWorker.state);
            if (newWorker.state === 'installed' && navigator.serviceWorker.controller) {
              // New service worker available and waiting
              console.log('[PWA] New version available! Showing update notification...');
              this.emit('updateAvailable', newWorker);
            }
          });
        }
      });

      // Check if there's already a waiting worker (from a previous page load)
      if (this.registration.waiting && navigator.serviceWorker.controller) {
        console.log('[PWA] Found waiting service worker from previous session');
        this.emit('updateAvailable', this.registration.waiting);
      }

      return this.registration;
    } catch (error) {
      console.error('Service Worker registration failed:', error);
      return null;
    }
  }

  /**
   * Show install prompt
   */
  async showInstallPrompt(): Promise<boolean> {
    if (!this.deferredPrompt) {
      console.warn('Install prompt not available');
      return false;
    }

    try {
      await this.deferredPrompt.prompt();
      const { outcome } = await this.deferredPrompt.userChoice;
      
      if (outcome === 'accepted') {
        console.log('User accepted install prompt');
        this.deferredPrompt = null;
        return true;
      } else {
        console.log('User dismissed install prompt');
        return false;
      }
    } catch (error) {
      console.error('Error showing install prompt:', error);
      return false;
    }
  }

  /**
   * Update service worker
   */
  async updateServiceWorker() {
    if (!this.registration) {
      console.warn('[PWA] No service worker registration');
      return;
    }

    const newWorker = this.registration.waiting;
    if (newWorker) {
      console.log('[PWA] Telling waiting service worker to skip waiting...');
      newWorker.postMessage({ type: 'SKIP_WAITING' });
      // Page will reload automatically when controllerchange fires
    } else {
      console.warn('[PWA] No waiting service worker to activate');
      // Force check for updates
      await this.registration.update();
    }
  }

  /**
   * User-initiated "force update" (pull-to-refresh on Home). Activates any waiting
   * worker, drops the app shell, API responses and temporary streams, then reloads.
   * Offline AUDIO and IMAGE caches are intentionally preserved (don't wipe downloads).
   */
  async forceUpdate(): Promise<void> {
    try {
      if (this.registration) {
        await this.registration.update();
        if (this.registration.waiting) {
          this.registration.waiting.postMessage({ type: 'SKIP_WAITING' });
        }
      }
      if ('caches' in window) {
        const names = await caches.keys();
        await Promise.all(
          names
            .filter((name) => isSoundWaveCache(name) && !/^soundwave-(?:audio|images)-/.test(name))
            .map((name) => caches.delete(name))
        );
      }
    } catch (error) {
      console.warn('[PWA] forceUpdate failed:', error);
    } finally {
      window.location.reload();
    }
  }

  /**
   * Message the active worker if there is one. `getRegistration` rather than `ready`, which
   * never settles without a worker, and a bounded wait, because a worker may not reply.
   */
  private async askWorker(
    message: { type: string; [detail: string]: unknown },
    { allowMissing = false } = {},
  ): Promise<boolean> {
    if (!('serviceWorker' in navigator)) return allowMissing;

    const registration = await navigator.serviceWorker.getRegistration();
    const worker = registration?.active;
    if (!worker) return allowMissing;

    return new Promise((resolve) => {
      const timer = setTimeout(() => resolve(false), WORKER_REPLY_TIMEOUT_MS);
      const messageChannel = new MessageChannel();
      messageChannel.port1.onmessage = (event) => {
        clearTimeout(timer);
        resolve(event.data.success);
      };
      worker.postMessage(message, [messageChannel.port2]);
    });
  }

  /**
   * The worker goes first: it must stop accepting in-flight fills before the final delete.
   * The page also deletes directly, even if the worker is absent or silent.
   */
  private async deleteCaches(shouldDelete: (name: string) => boolean): Promise<boolean> {
    if (!('caches' in window)) return false;

    try {
      // Never send CLEAR_CACHE from the page: older workers erase the whole
      // origin. Ask them to stop account writes, then clear shells here if
      // requested. On a prefix collision use a message older workers ignore.
      const collision = (await caches.keys()).some(conflictsWithLegacyClear);
      const acknowledged = await this.askWorker(
        { type: collision ? 'CLEAR_SOUNDWAVE_ACCOUNT_DATA' : 'CLEAR_ACCOUNT_DATA' },
        { allowMissing: true },
      );
      const cacheNames = await caches.keys();
      await Promise.all(cacheNames.filter(shouldDelete).map((name) => caches.delete(name)));
      // A legacy worker that ignored the scoped message can repopulate private
      // caches. Keep the owner recorded until a retry can confirm the clear.
      return !collision || acknowledged;
    } catch (error) {
      console.error('Error clearing cache:', error);
      return false;
    }
  }

  /**
   * Clear all SoundWave caches
   */
  async clearCache(): Promise<boolean> {
    return this.deleteCaches(isSoundWaveCache);
  }

  /**
   * Clear everything that belongs to the signed-in account; the public app shell stays, so
   * the app still starts offline. Rejects on failure so callers keep the data owner recorded.
   */
  async clearAccountCaches(): Promise<void> {
    const cleared = await this.deleteCaches(isAccountCache);
    if (!cleared && 'caches' in window) throw new Error('Could not clear account caches');
  }

  /**
   * Cache audio file for offline playback
   */
  async cacheAudio(url: string): Promise<boolean> {
    if (!('serviceWorker' in navigator)) {
      return false;
    }

    try {
      const registration = await navigator.serviceWorker.ready;
      const messageChannel = new MessageChannel();

      return new Promise((resolve) => {
        messageChannel.port1.onmessage = (event) => {
          resolve(event.data.success);
        };

        registration.active?.postMessage(
          { type: 'CACHE_AUDIO', url },
          [messageChannel.port2]
        );
      });
    } catch (error) {
      console.error('Error caching audio:', error);
      return false;
    }
  }

  /**
   * Request notification permission
   */
  async requestNotificationPermission(): Promise<NotificationPermission> {
    if (!('Notification' in window)) {
      console.warn('Notifications not supported');
      return 'denied';
    }

    if (Notification.permission === 'granted') {
      return 'granted';
    }

    if (Notification.permission !== 'denied') {
      const permission = await Notification.requestPermission();
      return permission;
    }

    return Notification.permission;
  }

  /**
   * Show local notification
   */
  async showNotification(title: string, options?: NotificationOptions): Promise<void> {
    if (Notification.permission !== 'granted') {
      return;
    }

    if (!this.registration) {
      // Fallback to browser notification
      new Notification(title, options);
      return;
    }

    await this.registration.showNotification(title, {
      icon: '/img/icons/icon-192x192.png',
      badge: '/img/icon-72x72.png',
      ...options,
    });
  }

  /**
   * Check if can install
   */
  canInstall(): boolean {
    return this.deferredPrompt !== null;
  }

  /**
   * Check if installed
   */
  getIsInstalled(): boolean {
    return this.isInstalled;
  }

  /**
   * Check if online
   */
  getIsOnline(): boolean {
    return this.isOnline;
  }

  /**
   * Event emitter
   */
  on(event: string, callback: Function) {
    if (!this.listeners.has(event)) {
      this.listeners.set(event, new Set());
    }
    this.listeners.get(event)!.add(callback);
  }

  off(event: string, callback: Function) {
    if (this.listeners.has(event)) {
      this.listeners.get(event)!.delete(callback);
    }
  }

  private emit(event: string, data: any) {
    if (this.listeners.has(event)) {
      this.listeners.get(event)!.forEach((callback) => callback(data));
    }
  }

  /**
   * Cache progress callback type
   */
  

  /**
   * Cache entire playlist for offline access with progress updates. A worker that goes
   * silent is told to stop, so a fill the page gave up on does not carry on unseen.
   */
  async cachePlaylist(
    playlistId: string, 
    audioUrls: string[],
    onProgress?: (progress: { current: number; total: number; percent: number; currentItem: string; status: string }) => void
  ): Promise<{ success: boolean; cached: number; failed: number; canceled: boolean }> {
    if (!('serviceWorker' in navigator)) {
      console.log('[PWA] Service Worker not supported');
      return { success: false, cached: 0, failed: 0, canceled: false };
    }

    try {
      const registration = await navigator.serviceWorker.ready;
      const messageChannel = new MessageChannel();

      return new Promise((resolve) => {
        let silenceTimer: ReturnType<typeof setTimeout>;
        const restartSilenceTimer = () => {
          clearTimeout(silenceTimer);
          silenceTimer = setTimeout(() => {
            console.error('[PWA] Playlist caching went silent');
            this.cancelPlaylistCache(playlistId).catch(console.error);
            resolve({ success: false, cached: 0, failed: audioUrls.length, canceled: false });
          }, PLAYLIST_FILL_SILENCE_TIMEOUT_MS);
        };
        restartSilenceTimer();

        messageChannel.port1.onmessage = (event) => {
          const data = event.data;
          
          // Handle progress updates
          if (data.type === 'progress') {
            restartSilenceTimer();
            if (onProgress) {
              onProgress({
                current: data.current,
                total: data.total,
                percent: data.percent,
                currentItem: data.currentItem,
                status: data.status
              });
            }
            return; // Don't resolve yet, wait for complete
          }
          
          // Handle completion
          if (data.type === 'complete' || data.success !== undefined) {
            clearTimeout(silenceTimer);
            console.log('[PWA] Playlist cache complete:', data);
            resolve({ 
              success: data.success, 
              cached: data.cached || 0, 
              failed: data.failed || 0,
              canceled: Boolean(data.canceled),
            });
          }
        };

        registration.active?.postMessage(
          { type: 'CACHE_PLAYLIST', playlistId, audioUrls },
          [messageChannel.port2]
        );
      });
    } catch (error) {
      console.error('Error caching playlist:', error);
      return { success: false, cached: 0, failed: audioUrls.length, canceled: false };
    }
  }

  /**
   * Stop a running fill. What already arrived stays, so saving again resumes from there.
   */
  async cancelPlaylistCache(playlistId: string): Promise<boolean> {
    return this.askWorker({ type: 'CANCEL_PLAYLIST_CACHE', playlistId });
  }

  /**
   * Remove playlist from cache
   */
  async removePlaylistCache(playlistId: string, audioUrls: string[]): Promise<boolean> {
    try {
      return await this.askWorker({ type: 'REMOVE_PLAYLIST_CACHE', playlistId, audioUrls });
    } catch (error) {
      console.error('Error removing playlist cache:', error);
      return false;
    }
  }

  /**
   * Get cache size estimate
   */
  async getCacheSize(): Promise<{ usage: number; quota: number } | null> {
    if ('storage' in navigator && 'estimate' in navigator.storage) {
      const estimate = await navigator.storage.estimate();
      return {
        usage: estimate.usage || 0,
        quota: estimate.quota || 0,
      };
    }
    return null;
  }
}

// Export singleton instance
export const pwaManager = new PWAManager();

// Export helper functions
export const registerServiceWorker = () => pwaManager.registerServiceWorker();
export const showInstallPrompt = () => pwaManager.showInstallPrompt();
export const updateServiceWorker = () => pwaManager.updateServiceWorker();
export const clearCache = () => pwaManager.clearCache();
export const cacheAudio = (url: string) => pwaManager.cacheAudio(url);
export const cachePlaylist = (playlistId: string, audioUrls: string[]) => 
  pwaManager.cachePlaylist(playlistId, audioUrls);
export const removePlaylistCache = (playlistId: string, audioUrls: string[]) =>
  pwaManager.removePlaylistCache(playlistId, audioUrls);
export const requestNotificationPermission = () => pwaManager.requestNotificationPermission();
export const showNotification = (title: string, options?: NotificationOptions) =>
  pwaManager.showNotification(title, options);
export const canInstall = () => pwaManager.canInstall();
export const isInstalled = () => pwaManager.getIsInstalled();
export const isOnline = () => pwaManager.getIsOnline();
export const getCacheSize = () => pwaManager.getCacheSize();
