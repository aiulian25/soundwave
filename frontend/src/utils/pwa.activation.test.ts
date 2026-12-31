import { afterEach, expect, it, vi } from 'vitest';
import { pwaManager } from './pwa';

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

it('expires acquisition without posting the abandoned fill when a worker arrives later', async () => {
  vi.useFakeTimers();
  let activate!: (worker: unknown) => void;
  const ready = new Promise(resolve => { activate = resolve; });
  vi.stubGlobal('navigator', { serviceWorker: { ready } });
  const result = pwaManager.cachePlaylist('slow', ['track']);
  await vi.advanceTimersByTimeAsync(31000);
  expect(await result).toMatchObject({ success: false, notStarted: true, canceled: false });
  const postMessage = vi.fn();
  activate({ active: { postMessage } });
  await vi.advanceTimersByTimeAsync(1);
  expect(postMessage).not.toHaveBeenCalled();
});
