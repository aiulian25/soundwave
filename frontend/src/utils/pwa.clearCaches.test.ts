import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { pwaManager } from './pwa';

const ACCOUNT_CACHES = ['soundwave-api-v3', 'soundwave-audio-v3', 'soundwave-stream-v1', 'soundwave-images-v5'];
const SHELL_CACHE = 'soundwave-v20';
const OLD_SHELL = 'soundwave-v19';
const LEGACY_ACCOUNT = ['soundwave-api-v1', 'soundwave-audio-v2', 'soundwave-images-v4'];
const UNRELATED = [
  'sibling-cache', 'sibling-soundwave-v19', 'soundwave-v19-backup', 'soundwave-custom-v1',
  'soundwave-api-v3-backup', 'soundwave-audio-team', 'soundwave-images-v', 'soundwave-stream-1',
];
const WORKER_SOURCE = readFileSync(resolve(__dirname, '../../public/service-worker.js'), 'utf8');

// Exercise worker cleanup separately from the page's final pass. Either pass alone
// could erase another app's data or conceal the other's failure to remove ours.
async function runWorkerCleanup(type: 'activate' | 'CLEAR_CACHE' | 'CLEAR_ACCOUNT_DATA' | 'CLEAR_SOUNDWAVE_ACCOUNT_DATA') {
  const listeners: Record<string, (event: unknown) => void> = {};
  const claim = vi.fn();
  const reply = vi.fn();
  new Function('self', 'caches', WORKER_SOURCE)({
    addEventListener: (name: string, listener: (event: unknown) => void) => { listeners[name] = listener; },
    clients: { claim },
  }, caches);
  const work: Promise<unknown>[] = [];
  listeners[type === 'activate' ? 'activate' : 'message']({
    data: { type },
    ports: [{ postMessage: reply }],
    waitUntil: (promise: Promise<unknown>) => { work.push(promise); },
  });
  await Promise.all(work);
  if (type === 'activate') expect(claim).toHaveBeenCalledOnce();
  else expect(reply).toHaveBeenCalledWith({ success: true });
}

describe('SoundWave cache maintenance on a shared origin', () => {
  let cacheNames: string[];

  beforeEach(() => {
    cacheNames = [...UNRELATED, OLD_SHELL, SHELL_CACHE, ...LEGACY_ACCOUNT, ...ACCOUNT_CACHES];
    vi.stubGlobal('caches', {
      keys: async () => [...cacheNames],
      open: async () => ({ keys: async () => [] }),
      delete: async (name: string) => {
        cacheNames = cacheNames.filter((existing) => existing !== name);
        return true;
      },
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  const stubServiceWorker = (getRegistration: () => Promise<unknown>) =>
    vi.stubGlobal('navigator', { ...navigator, serviceWorker: { getRegistration } });

  it('activation retires the old shell and old account versions while keeping all current caches', async () => {
    await runWorkerCleanup('activate');
    expect(cacheNames).toEqual([...UNRELATED, SHELL_CACHE, ...ACCOUNT_CACHES]);
  });

  it.each(['CLEAR_ACCOUNT_DATA', 'CLEAR_SOUNDWAVE_ACCOUNT_DATA'] as const)('%s clears only account caches, including retired versions', async type => {
    await runWorkerCleanup(type);
    expect(cacheNames).toEqual([...UNRELATED, OLD_SHELL, SHELL_CACHE]);
  });

  it('worker clear-all removes every SoundWave cache and leaves other buckets alone', async () => {
    await runWorkerCleanup('CLEAR_CACHE');
    expect(cacheNames).toEqual(UNRELATED);
  });

  it('force update refreshes shells, API responses and temporary streams, then reloads', async () => {
    const reload = vi.spyOn(window.location, 'reload').mockImplementation(() => undefined);
    await pwaManager.forceUpdate();
    expect(cacheNames).toEqual([
      ...UNRELATED, 'soundwave-audio-v2', 'soundwave-images-v4', 'soundwave-audio-v3', 'soundwave-images-v5',
    ]);
    expect(reload).toHaveBeenCalledOnce();
  });

  it('removes account caches directly when no worker is registered', async () => {
    stubServiceWorker(async () => undefined);
    await pwaManager.clearAccountCaches();
    expect(cacheNames).toEqual([...UNRELATED, OLD_SHELL, SHELL_CACHE]);
  });

  it('falls back after a worker timeout when the legacy account clear is safe', async () => {
    cacheNames = ['sibling-cache', SHELL_CACHE, ...ACCOUNT_CACHES];
    vi.useFakeTimers();
    stubServiceWorker(async () => ({ active: { postMessage: vi.fn() } }));
    const clearing = pwaManager.clearAccountCaches();
    await vi.runAllTimersAsync();
    await clearing;
    expect(cacheNames).toEqual(['sibling-cache', SHELL_CACHE]);
  });

  it('tells the worker first, so it stops accepting late writes before the final delete', async () => {
    cacheNames = ['sibling-cache', SHELL_CACHE, ...ACCOUNT_CACHES];
    const postMessage = vi.fn((_message: unknown, [port]: MessagePort[]) => {
      expect(cacheNames).toContain(ACCOUNT_CACHES[0]);
      port.postMessage({ success: true });
    });
    stubServiceWorker(async () => ({ active: { postMessage } }));
    await pwaManager.clearAccountCaches();
    expect(postMessage).toHaveBeenCalledOnce();
    expect(postMessage.mock.calls[0][0]).toEqual({ type: 'CLEAR_ACCOUNT_DATA' });
    expect(cacheNames).toEqual(['sibling-cache', SHELL_CACHE]);
  });

  it.each(['clearCache', 'clearAccountCaches'] as const)('%s cannot certify a clear when an old worker could still write', async (action) => {
    vi.useFakeTimers();
    const postMessage = vi.fn(({ type }: { type: string }) => {
      // Previous workers clear the whole origin or every matching prefix.
      // Like a real older worker, ignore unknown messages.
      if (type === 'CLEAR_CACHE') cacheNames = [];
      if (type === 'CLEAR_ACCOUNT_DATA') {
        cacheNames = cacheNames.filter(name => !/^soundwave-(api|audio|stream|images)-/.test(name));
      }
    });
    stubServiceWorker(async () => ({ active: { postMessage } }));
    const clearing = action === 'clearCache'
      ? expect(pwaManager.clearCache()).resolves.toBe(false)
      : expect(pwaManager.clearAccountCaches()).rejects.toThrow('Could not clear account caches');
    await Promise.all([clearing, vi.runAllTimersAsync()]);
    expect(postMessage).toHaveBeenCalledOnce();
    expect(cacheNames).toEqual(action === 'clearCache' ? UNRELATED : [...UNRELATED, OLD_SHELL, SHELL_CACHE]);
  });

  it('accepts the updated worker’s acknowledgement when a legacy prefix overlaps', async () => {
    const postMessage = vi.fn(({ type }: { type: string }, [port]: MessagePort[]) => {
      expect(type).toBe('CLEAR_SOUNDWAVE_ACCOUNT_DATA');
      expect(cacheNames).toContain(ACCOUNT_CACHES[0]);
      port.postMessage({ success: true });
    });
    stubServiceWorker(async () => ({ active: { postMessage } }));
    await pwaManager.clearAccountCaches();
    expect(postMessage).toHaveBeenCalledOnce();
    expect(cacheNames).toEqual([...UNRELATED, OLD_SHELL, SHELL_CACHE]);
  });

  it('a full clear also removes the shell', async () => {
    stubServiceWorker(async () => undefined);
    expect(await pwaManager.clearCache()).toBe(true);
    expect(cacheNames).toEqual(UNRELATED);
  });
});
