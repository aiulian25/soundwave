/**
 * Wake Lock API utility for keeping the screen awake during playback.
 *
 * Only needed while audio is routed through Web Audio (the visualizer or equalizer is on),
 * because browsers suspend an AudioContext when the page is hidden. Plain <audio> playback
 * uses the platform's media pipeline and keeps going with the screen off, so the lock is NOT
 * requested in that case — holding it would keep the display and GPU powered for the whole
 * listening session.
 *
 * Also honoured when the user opts in via the `keep_screen_on` setting (e.g. to read lyrics),
 * which is off by default.
 */

class WakeLockManager {
  private wakeLock: WakeLockSentinel | null = null;
  private readonly isSupported = typeof navigator !== 'undefined' && !!navigator.wakeLock?.request;
  private wanted = false;
  private revision = 0;
  private pending?: { revision: number; result: Promise<boolean> };

  constructor() {
    if (typeof document !== 'undefined') {
      document.addEventListener('visibilitychange', this.handleVisibilityChange);
    }
  }

  async request(): Promise<boolean> {
    if (!this.isSupported) return false;
    this.wanted = true;
    if (this.isWakeLockActive()) return true;
    const revision = this.revision;
    if (this.pending) {
      if (this.pending.revision === revision) return this.pending.result;
      // A pause cancelled the previous acquisition. Wait for its disposal.
      await this.pending.result;
      return revision === this.revision && this.request();
    }
    const result = this.acquire(revision).finally(() => { this.pending = undefined; });
    this.pending = { revision, result };
    return result;
  }

  private async acquire(revision: number): Promise<boolean> {
    try {
      const lock = await navigator.wakeLock.request('screen');
      if (revision !== this.revision || lock.released) {
        if (!lock.released) await lock.release();
        return false;
      }
      this.wakeLock = lock;
      lock.addEventListener('release', () => {
        if (this.wakeLock === lock) this.wakeLock = null;
      }, { once: true });
      return true;
    } catch {
      // Browsers may refuse a lock for power or visibility reasons.
      return false;
    }
  }

  async release(): Promise<void> {
    this.wanted = false;
    this.revision++;
    const lock = this.wakeLock;
    this.wakeLock = null;
    if (lock && !lock.released) {
      try {
        await lock.release();
      } catch (error) {
        console.warn('[WakeLock] Error releasing wake lock:', error);
      }
    }
  }

  private handleVisibilityChange = () => {
    if (this.wanted && document.visibilityState === 'visible') void this.request();
  };

  isWakeLockActive(): boolean {
    return this.wakeLock !== null && !this.wakeLock.released;
  }

  /**
   * Check if Wake Lock API is supported
   */
  isAPISupported(): boolean {
    return this.isSupported;
  }

  /**
   * Cleanup - should be called on unmount
   */
  cleanup(): void {
    if (typeof document !== 'undefined') {
      document.removeEventListener('visibilitychange', this.handleVisibilityChange);
    }
    this.release();
  }
}

// Singleton instance
export const wakeLockManager = new WakeLockManager();

// Export helper functions
export const requestWakeLock = () => wakeLockManager.request();
export const releaseWakeLock = () => wakeLockManager.release();
export const isWakeLockActive = () => wakeLockManager.isWakeLockActive();
export const isWakeLockSupported = () => wakeLockManager.isAPISupported();
