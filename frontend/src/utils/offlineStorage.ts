/**
 * Offline storage manager using IndexedDB for complex data
 */

import { captureAccountRequest } from './accountRequests';

const DB_NAME = 'soundwave-offline';
const DB_VERSION = 4; // Increment version to add a store
const STORES = {
  AUDIO_QUEUE: 'audioQueue',
  FAVORITES: 'favorites',
  PLAYLISTS: 'playlists',
  SETTINGS: 'settings',
  PENDING_UPLOADS: 'pendingUploads',
  LYRICS: 'lyrics',
  LISTENING_OUTBOX: 'listeningOutbox',
  LYRICS_TIMING_DRAFTS: 'lyricsTimingDrafts',
};

export interface LyricsTimingDraft {
  youtube_id: string;
  draft_id?: string; // Older drafts predate per-write IDs.
  base_revision: string;
  lines: { timeMs: number; text: string }[];
}

class OfflineStorageManager {
  private db: IDBDatabase | null = null;

  /**
   * Initialize IndexedDB
   */
  async init(): Promise<void> {
    return new Promise((resolve, reject) => {
      const request = indexedDB.open(DB_NAME, DB_VERSION);

      request.onerror = () => reject(request.error);
      request.onsuccess = () => {
        this.db = request.result;
        // Another tab is upgrading: let go, or its upgrade waits on this tab forever.
        this.db.onversionchange = () => {
          this.db?.close();
          this.db = null;
        };
        resolve();
      };

      request.onupgradeneeded = (event) => {
        const db = (event.target as IDBOpenDBRequest).result;

        // Create object stores
        if (!db.objectStoreNames.contains(STORES.AUDIO_QUEUE)) {
          db.createObjectStore(STORES.AUDIO_QUEUE, { keyPath: 'id' });
        }
        if (!db.objectStoreNames.contains(STORES.FAVORITES)) {
          const favStore = db.createObjectStore(STORES.FAVORITES, { keyPath: 'id' });
          favStore.createIndex('timestamp', 'timestamp', { unique: false });
        }
        if (!db.objectStoreNames.contains(STORES.PLAYLISTS)) {
          db.createObjectStore(STORES.PLAYLISTS, { keyPath: 'id' });
        }
        if (!db.objectStoreNames.contains(STORES.SETTINGS)) {
          db.createObjectStore(STORES.SETTINGS, { keyPath: 'key' });
        }
        if (!db.objectStoreNames.contains(STORES.PENDING_UPLOADS)) {
          const uploadStore = db.createObjectStore(STORES.PENDING_UPLOADS, {
            keyPath: 'id',
            autoIncrement: true,
          });
          uploadStore.createIndex('timestamp', 'timestamp', { unique: false });
        }
        // Lyrics cache for offline access
        if (!db.objectStoreNames.contains(STORES.LYRICS)) {
          db.createObjectStore(STORES.LYRICS, { keyPath: 'youtube_id' });
        }
        if (!db.objectStoreNames.contains(STORES.LISTENING_OUTBOX)) {
          db.createObjectStore(STORES.LISTENING_OUTBOX, { keyPath: 'event_id' });
        }

        if (!db.objectStoreNames.contains(STORES.LYRICS_TIMING_DRAFTS)) {
          db.createObjectStore(STORES.LYRICS_TIMING_DRAFTS, { keyPath: 'youtube_id' });
        }
      };
    });
  }

  /**
   * Get data from store
   */
  async get(storeName: string, key: string | number): Promise<any> {
    try {
      if (!this.db) await this.init();
      
      // Check if the store exists
      if (!this.db!.objectStoreNames.contains(storeName)) {
        console.log(`[OfflineStorage] Store ${storeName} does not exist`);
        return null;
      }

      return new Promise((resolve, reject) => {
        const transaction = this.db!.transaction(storeName, 'readonly');
        const store = transaction.objectStore(storeName);
        const request = store.get(key);

        request.onsuccess = () => resolve(request.result);
        request.onerror = () => reject(request.error);
      });
    } catch (err) {
      console.error(`[OfflineStorage] Error getting from ${storeName}:`, err);
      return null;
    }
  }

  /**
   * Get all data from store
   */
  async getAll(storeName: string): Promise<any[]> {
    try {
      if (!this.db) await this.init();
      
      // Check if the store exists
      if (!this.db!.objectStoreNames.contains(storeName)) {
        console.log(`[OfflineStorage] Store ${storeName} does not exist`);
        return [];
      }

      return new Promise((resolve, reject) => {
        const transaction = this.db!.transaction(storeName, 'readonly');
        const store = transaction.objectStore(storeName);
        const request = store.getAll();

        request.onsuccess = () => resolve(request.result);
        request.onerror = () => reject(request.error);
      });
    } catch (err) {
      console.error(`[OfflineStorage] Error getting all from ${storeName}:`, err);
      return [];
    }
  }

  /**
   * Run one write and settle when the transaction does: a request can succeed and its
   * transaction still abort (for example over quota), and then nothing was stored.
   */
  private async write(storeName: string, operation: (store: IDBObjectStore) => void): Promise<void> {
    if (!this.db) await this.init();

    return new Promise((resolve, reject) => {
      const transaction = this.db!.transaction(storeName, 'readwrite');
      transaction.oncomplete = () => resolve();
      transaction.onerror = () => reject(transaction.error);
      transaction.onabort = () => reject(transaction.error ?? new Error(`Write to ${storeName} was aborted`));
      operation(transaction.objectStore(storeName));
    });
  }

  /**
   * Put data into store
   */
  async put(storeName: string, data: any): Promise<void> {
    return this.write(storeName, (store) => store.put(data));
  }

  /**
   * Delete data from store
   */
  async delete(storeName: string, key: string | number): Promise<void> {
    return this.write(storeName, (store) => store.delete(key));
  }

  /**
   * Clear all data from store
   */
  async clear(storeName: string): Promise<void> {
    return this.write(storeName, (store) => store.clear());
  }

  // Convenience methods for specific stores

  async saveAudioQueue(queue: any[]): Promise<void> {
    await this.clear(STORES.AUDIO_QUEUE);
    for (const item of queue) {
      await this.put(STORES.AUDIO_QUEUE, item);
    }
  }

  async getAudioQueue(): Promise<any[]> {
    return await this.getAll(STORES.AUDIO_QUEUE);
  }

  async addFavorite(item: any): Promise<void> {
    await this.put(STORES.FAVORITES, {
      ...item,
      timestamp: Date.now(),
    });
  }

  async removeFavorite(id: string | number): Promise<void> {
    await this.delete(STORES.FAVORITES, id);
  }

  async getFavorites(): Promise<any[]> {
    return await this.getAll(STORES.FAVORITES);
  }

  async addPendingUpload(upload: any): Promise<void> {
    await this.put(STORES.PENDING_UPLOADS, {
      ...upload,
      timestamp: Date.now(),
    });
  }

  async getPendingUploads(): Promise<any[]> {
    return await this.getAll(STORES.PENDING_UPLOADS);
  }

  async removePendingUpload(id: number): Promise<void> {
    await this.delete(STORES.PENDING_UPLOADS, id);
  }

  async saveSetting(key: string, value: any): Promise<void> {
    await this.put(STORES.SETTINGS, { key, value });
  }

  async getSetting(key: string): Promise<any> {
    const result = await this.get(STORES.SETTINGS, key);
    return result?.value;
  }

  /**
   * Playlist-specific methods for offline access
   */
  async savePlaylist(playlist: any): Promise<void> {
    await this.put(STORES.PLAYLISTS, {
      ...playlist,
      offline: true,
      lastSync: Date.now(),
    });
  }

  async getPlaylist(id: string | number): Promise<any> {
    return await this.get(STORES.PLAYLISTS, id);
  }

  /**
   * Get playlist by playlist_id (YouTube playlist ID string)
   */
  async getPlaylistByPlaylistId(playlistId: string): Promise<any> {
    const playlists = await this.getAll(STORES.PLAYLISTS);
    return playlists.find(p => p.playlist_id === playlistId) || null;
  }

  async getPlaylists(): Promise<any[]> {
    return await this.getAll(STORES.PLAYLISTS);
  }

  async getOfflinePlaylists(): Promise<any[]> {
    const playlists = await this.getAll(STORES.PLAYLISTS);
    return playlists.filter(p => p.offline);
  }

  async removePlaylist(id: string | number): Promise<void> {
    await this.delete(STORES.PLAYLISTS, id);
  }

  async updatePlaylistSyncStatus(id: string | number, status: string): Promise<void> {
    const playlist = await this.getPlaylist(id);
    if (playlist) {
      playlist.syncStatus = status;
      playlist.lastSync = Date.now();
      await this.put(STORES.PLAYLISTS, playlist);
    }
  }

  /**
   * Clear all offline data (useful for logout)
   */
  async clearAllData(): Promise<void> {
    await this.clear(STORES.AUDIO_QUEUE);
    await this.clear(STORES.FAVORITES);
    await this.clear(STORES.PLAYLISTS);
    await this.clear(STORES.PENDING_UPLOADS);
    await this.clear(STORES.LYRICS);
    await this.clear(STORES.LISTENING_OUTBOX);
    await this.clear(STORES.LYRICS_TIMING_DRAFTS);
    // Keep settings
  }

  async saveLyricsTimingDraft(draft: LyricsTimingDraft): Promise<void> {
    await this.put(STORES.LYRICS_TIMING_DRAFTS, draft);
  }

  async getLyricsTimingDraft(youtubeId: string): Promise<LyricsTimingDraft | undefined> {
    return this.get(STORES.LYRICS_TIMING_DRAFTS, youtubeId);
  }

  async removeLyricsTimingDraft(youtubeId: string, expectedDraftId: string): Promise<void> {
    if (!expectedDraftId) return;

    // A different tab can replace the draft while the server is replying.
    // Compare and delete in one transaction so a write cannot slip between them.
    await this.write(STORES.LYRICS_TIMING_DRAFTS, (store) => {
      const request = store.get(youtubeId);
      request.onsuccess = () => {
        if (request.result?.draft_id === expectedDraftId) store.delete(youtubeId);
      };
    });
  }

  async saveListeningEvent(event: any): Promise<void> {
    await this.put(STORES.LISTENING_OUTBOX, event);
  }

  async getListeningEvents(): Promise<any[]> {
    return await this.getAll(STORES.LISTENING_OUTBOX);
  }

  async removeListeningEvent(eventId: string): Promise<void> {
    await this.delete(STORES.LISTENING_OUTBOX, eventId);
  }

  /**
   * Lyrics-specific methods for offline access
   */
  async saveLyrics(youtubeId: string, lyricsData: any, account = captureAccountRequest()): Promise<void> {
    // Opening the database can outlive a sign-out. Check inside the write transaction.
    await this.write(STORES.LYRICS, store => {
      if (!account?.isCurrent()) return;
      store.put({ ...lyricsData, youtube_id: youtubeId, owner: account.owner, cachedAt: Date.now() });
    });
  }

  async getLyrics(youtubeId: string, account = captureAccountRequest()): Promise<any> {
    if (!account?.isCurrent()) return undefined;
    const row = await this.get(STORES.LYRICS, youtubeId);
    // Older entries have no reliable owner. Treat them as a miss until refreshed.
    if (!account.isCurrent() || (row && row.owner !== account.owner)) return undefined;
    return row;
  }

  async removeLyrics(youtubeId: string, account = captureAccountRequest()): Promise<void> {
    await this.write(STORES.LYRICS, store => {
      if (account?.isCurrent()) store.delete(youtubeId);
    });
  }
}

// Export singleton instance
export const offlineStorage = new OfflineStorageManager();

// Initialize on load
offlineStorage.init().catch((error) => {
  console.error('Failed to initialize offline storage:', error);
});
