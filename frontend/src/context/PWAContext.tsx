import React, { createContext, useContext, useState, useEffect, ReactNode } from 'react';
import { waitForActivation, offlineSupport, pwaManager, type CacheProgress, type OfflineSupport } from '../utils/pwa';

export type { CacheProgress } from '../utils/pwa';

interface CacheResult {
  success: boolean;
  cached: number;
  failed: number;
  canceled: boolean;
  notStarted?: boolean;
}

interface PWAContextType {
  /** Null until the service worker registration has answered. */
  offlineSupport: OfflineSupport | null;
  isOnline: boolean;
  canInstall: boolean;
  isInstalled: boolean;
  isUpdateAvailable: boolean;
  cacheSize: { usage: number; quota: number } | null;
  updateCacheSize: () => Promise<void>;
  showInstallPrompt: () => Promise<boolean>;
  updateApp: () => Promise<void>;
  clearCache: () => Promise<boolean>;
  cacheAudio: (url: string) => Promise<boolean>;
  cachePlaylist: (playlistId: string, audioUrls: string[], onProgress?: (progress: CacheProgress) => void) => Promise<CacheResult>;
  cancelPlaylistCache: (playlistId: string) => Promise<boolean>;
  removePlaylistCache: (playlistId: string, audioUrls: string[]) => Promise<boolean>;
}

const PWAContext = createContext<PWAContextType | undefined>(undefined);

export const usePWA = () => {
  const context = useContext(PWAContext);
  if (!context) {
    throw new Error('usePWA must be used within PWAProvider');
  }
  return context;
};

interface PWAProviderProps {
  children: ReactNode;
}

export const PWAProvider: React.FC<PWAProviderProps> = ({ children }) => {
  const [offlineSupportState, setOfflineSupportState] = useState<OfflineSupport | null>(null);
  const [isOnline, setIsOnline] = useState(navigator.onLine);
  const [canInstall, setCanInstall] = useState(false);
  const [isInstalled, setIsInstalled] = useState(pwaManager.getIsInstalled());
  const [isUpdateAvailable, setIsUpdateAvailable] = useState(false);
  const [cacheSize, setCacheSize] = useState<{ usage: number; quota: number } | null>(null);

  const updateCacheSize = async () => {
    const size = await pwaManager.getCacheSize();
    setCacheSize(size);
  };

  useEffect(() => {
    // Register the service worker and keep what came of it: unsupported, refused, still
    // installing or ready. A worker that is installing becomes ready without a reload.
    let isMounted = true;
    const activation = new AbortController();
    pwaManager.registerServiceWorker().then(async (registration) => {
      if (!isMounted) return;
      const support = offlineSupport(registration);
      setOfflineSupportState(support);
      if (support !== 'installing') return;
      const worker = await waitForActivation(registration, activation.signal);
      if (!isMounted) return;
      setOfflineSupportState(worker ? 'ready' : 'unavailable');
      if (!worker) {
        // A slow install or a later retry can still activate in this tab.
        navigator.serviceWorker.ready.then(active => {
          if (isMounted) setOfflineSupportState(offlineSupport(active));
        }, () => {});
      }
    });

    // Set up event listeners
    const handleOnline = () => setIsOnline(true);
    const handleOffline = () => setIsOnline(false);
    const handleCanInstall = () => setCanInstall(true);
    const handleInstalled = () => {
      setIsInstalled(true);
      setCanInstall(false);
    };
    const handleUpdate = () => setIsUpdateAvailable(true);

    pwaManager.on('online', handleOnline);
    pwaManager.on('offline', handleOffline);
    pwaManager.on('canInstall', handleCanInstall);
    pwaManager.on('installed', handleInstalled);
    pwaManager.on('updateAvailable', handleUpdate);

    // Get cache size
    updateCacheSize();

    // Check initial install state
    setCanInstall(pwaManager.canInstall());

    return () => {
      isMounted = false;
      activation.abort();
      pwaManager.off('online', handleOnline);
      pwaManager.off('offline', handleOffline);
      pwaManager.off('canInstall', handleCanInstall);
      pwaManager.off('installed', handleInstalled);
      pwaManager.off('updateAvailable', handleUpdate);
    };
  }, []);

  const showInstallPrompt = async () => {
    return await pwaManager.showInstallPrompt();
  };

  /** Loads the new version; rejects, leaving the notice in place, if it could not be activated. */
  const updateApp = async () => {
    await pwaManager.updateServiceWorker();
    setIsUpdateAvailable(false);
  };

  const clearCache = async () => {
    const result = await pwaManager.clearCache();
    if (result) {
      const size = await pwaManager.getCacheSize();
      setCacheSize(size);
    }
    return result;
  };

  const cacheAudio = async (url: string) => {
    const result = await pwaManager.cacheAudio(url);
    if (result) {
      const size = await pwaManager.getCacheSize();
      setCacheSize(size);
    }
    return result;
  };

  const cachePlaylist = async (playlistId: string, audioUrls: string[], onProgress?: (progress: CacheProgress) => void) => {
    const result = await pwaManager.cachePlaylist(playlistId, audioUrls, onProgress);
    if (!result.notStarted) setCacheSize(await pwaManager.getCacheSize());
    return result;
  };

  const removePlaylistCache = async (playlistId: string, audioUrls: string[]) => {
    const result = await pwaManager.removePlaylistCache(playlistId, audioUrls);
    // A failed removal may still have freed space for some of the tracks.
    setCacheSize(await pwaManager.getCacheSize());
    return result;
  };

  const value: PWAContextType = {
    offlineSupport: offlineSupportState,
    isOnline,
    canInstall,
    isInstalled,
    isUpdateAvailable,
    cacheSize,
    updateCacheSize,
    showInstallPrompt,
    updateApp,
    clearCache,
    cacheAudio,
    cachePlaylist,
    cancelPlaylistCache: (playlistId: string) => pwaManager.cancelPlaylistCache(playlistId),
    removePlaylistCache,
  };

  return <PWAContext.Provider value={value}>{children}</PWAContext.Provider>;
};
