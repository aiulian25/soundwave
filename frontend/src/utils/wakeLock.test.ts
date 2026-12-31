import { afterEach, expect, it, vi } from 'vitest';

class Sentinel extends EventTarget {
  released = false;
  release = vi.fn(async () => {
    this.released = true;
    this.dispatchEvent(new Event('release'));
  });
}

const visible = () => document.dispatchEvent(new Event('visibilitychange'));
async function manager(request?: () => Promise<Sentinel>) {
  vi.resetModules();
  vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
  vi.stubGlobal('navigator', request ? { wakeLock: { request } } : {});
  return (await import('./wakeLock')).wakeLockManager;
}

afterEach(async () => {
  (await import('./wakeLock')).wakeLockManager.cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it('reacquires once on visibility, ignores stale release and stops on pause', async () => {
  const first = new Sentinel();
  const second = new Sentinel();
  const request = vi.fn().mockResolvedValueOnce(first).mockResolvedValue(second);
  const lock = await manager(request);
  expect(await lock.request()).toBe(true);
  await first.release();
  expect(lock.isWakeLockActive()).toBe(false);
  visible();
  visible();
  await vi.waitFor(() => expect(lock.isWakeLockActive()).toBe(true));
  first.dispatchEvent(new Event('release'));
  expect(lock.isWakeLockActive()).toBe(true);
  await lock.release();
  visible();
  expect(second.release).toHaveBeenCalledOnce();
  expect(request).toHaveBeenCalledTimes(2);
});

it.each(['pause', 'cleanup'])('releases a late result after %s', async action => {
  let resolve!: (sentinel: Sentinel) => void;
  const pending = new Promise<Sentinel>(done => { resolve = done; });
  const request = vi.fn(() => pending);
  const lock = await manager(request);
  const calls = [lock.request(), lock.request()];
  if (action === 'pause') await lock.release();
  else lock.cleanup();
  const late = new Sentinel();
  resolve(late);
  expect(await Promise.all(calls)).toEqual([false, false]);
  expect(late.release).toHaveBeenCalledOnce();
  expect(request).toHaveBeenCalledOnce();
  expect(lock.isWakeLockActive()).toBe(false);
});

it('tolerates refusal', async () => {
  const lock = await manager(vi.fn().mockRejectedValue(new Error('denied')));
  expect(await lock.request()).toBe(false);
  expect(lock.isWakeLockActive()).toBe(false);
});

it('tolerates unsupported browsers', async () => {
  const lock = await manager();
  expect(await lock.request()).toBe(false);
});

it('waits for the cancelled request before acquiring for resumed playback', async () => {
  let resolve!: (sentinel: Sentinel) => void;
  const pending = new Promise<Sentinel>(done => { resolve = done; });
  const request = vi.fn().mockReturnValueOnce(pending).mockResolvedValue(new Sentinel());
  const lock = await manager(request);
  const first = lock.request();
  await lock.release();
  const resumed = lock.request();
  expect(request).toHaveBeenCalledOnce();
  const late = new Sentinel();
  resolve(late);
  expect(await first).toBe(false);
  expect(await resumed).toBe(true);
  expect(late.release).toHaveBeenCalledOnce();
  expect(request).toHaveBeenCalledTimes(2);
});
