// @vitest-environment node
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it, vi } from 'vitest';

// Runs the real worker script with real Response and Blob objects, so bytes and headers are
// what a browser would receive.
const WORKER_SOURCE = readFileSync(resolve(__dirname, '../../public/service-worker.js'), 'utf8');
const ORIGIN = 'https://soundwave.test';
const AUDIO_CACHE = 'soundwave-audio-v3';
const STREAM_CACHE = 'soundwave-stream-v1';
const OLD_SHELL_CACHE = 'soundwave-v19';
const PINNED_PATH = '/api/audio/track/download/';
const CASUAL_PATH = '/media/owner/track.m4a';
const TEN_BYTES = '0123456789';
const CONTENT_TYPE = 'audio/mp4';

// Django's test_media_ranges.py runs the same requests against the online media view.
const mediaRanges: Array<{
  source: string;
  cases: Array<{ range: string | null; status: number; body: string; contentRange: string | null }>;
}> = JSON.parse(readFileSync(resolve(__dirname, '../../../backend/common/tests/fixtures/media_ranges.json'), 'utf8'));

function loadWorker(body = TEN_BYTES, fetchImplementation = vi.fn()) {
  const stored = () => new Response(body, { status: 200, headers: { 'Content-Type': CONTENT_TYPE } });
  const stores = new Map<string, Map<string, Response>>([
    [AUDIO_CACHE, new Map([[`${ORIGIN}${PINNED_PATH}`, stored()]])],
    [STREAM_CACHE, new Map([[`${ORIGIN}${CASUAL_PATH}`, stored()]])],
    [OLD_SHELL_CACHE, new Map()],
  ]);
  const keyOf = (key: any) => (typeof key === 'string' ? new URL(key, ORIGIN).href : key.url);
  const copyOf = (response?: Response) => response?.clone();
  const cachesApi = {
    open: async (name: string) => {
      if (!stores.has(name)) stores.set(name, new Map());
      const store = stores.get(name)!;
      return {
        match: async (key: any) => copyOf(store.get(keyOf(key))),
        put: async (key: any, value: Response) => void store.set(keyOf(key), value),
        delete: async (key: any) => store.delete(keyOf(key)),
        keys: async () => [...store.keys()].map((url) => ({ url })),
        addAll: async () => undefined,
      };
    },
    keys: async () => [...stores.keys()],
    delete: async (name: string) => stores.delete(name),
    match: async (key: any) => copyOf([...stores.values()].map((store) => store.get(keyOf(key))).find(Boolean)),
  };
  const listeners: Record<string, (event: any) => void> = {};
  const self = {
    addEventListener: (type: string, listener: (event: any) => void) => { listeners[type] = listener; },
    location: { origin: ORIGIN },
    skipWaiting: vi.fn(),
    clients: { claim: vi.fn() },
  };
  new Function('self', 'caches', 'fetch', 'clients', 'console', WORKER_SOURCE)(
    self,
    cachesApi,
    fetchImplementation,
    self.clients,
    { log: () => undefined, warn: () => undefined, error: () => undefined },
  );

  const request = (path: string, range?: string) => {
    let responded: Promise<Response> | undefined;
    const headers = new Headers(range === undefined ? {} : { Range: range });
    listeners.fetch({
      request: { url: `${ORIGIN}${path}`, method: 'GET', headers, destination: 'audio', mode: 'cors' },
      respondWith: (promise: Promise<Response>) => { responded = promise; },
    });
    return responded!;
  };
  const activate = () => {
    const pending: Promise<unknown>[] = [];
    listeners.activate({ waitUntil: (work: Promise<unknown>) => pending.push(work) });
    return Promise.all(pending);
  };
  return { request, activate, stores };
}

const BOTH_CACHED_PATHS = [['pinned', PINNED_PATH], ['casual', CASUAL_PATH]];

describe.each(BOTH_CACHED_PATHS)('byte ranges on the %s cache path', (_name, path) => {
  for (const { source, cases } of mediaRanges) {
    it.each(cases)(`$range on ${source.length} bytes gives $status`, async ({ range, status, body, contentRange }) => {
      const response = await loadWorker(source).request(path, range ?? undefined);

      expect(response.status).toBe(status);
      expect(await response.text()).toBe(body);
      expect(response.headers.get('content-range')).toBe(contentRange);
      if (range) {
        expect(response.headers.get('accept-ranges')).toBe('bytes');
        expect(response.headers.get('content-length')).toBe(String(body.length));
      }
      if (status !== 416) expect(response.headers.get('content-type')).toBe(CONTENT_TYPE);
    });
  }

  it('serves repeated ranges, because the stored response stays readable', async () => {
    const worker = loadWorker();

    expect(await (await worker.request(path, 'bytes=0-0')).text()).toBe('0');
    expect(await (await worker.request(path, 'bytes=-1')).text()).toBe('9');
  });
});

describe('around the range handling', () => {
  it('a casual track not in the cache still goes to the network with its range', async () => {
    const networkResponse = new Response('from network', { status: 206 });
    const fetchMock = vi.fn(async () => networkResponse);
    const worker = loadWorker(TEN_BYTES, fetchMock);

    const response = await worker.request('/media/owner/other.m4a', 'bytes=0-1');

    expect(response).toBe(networkResponse);
    expect(fetchMock).toHaveBeenCalledOnce();
  });

  it('a worker update keeps pinned audio and retires the old shell', async () => {
    const worker = loadWorker();

    await worker.activate();

    expect(worker.stores.get(AUDIO_CACHE)!.has(`${ORIGIN}${PINNED_PATH}`)).toBe(true);
    expect(worker.stores.has(OLD_SHELL_CACHE)).toBe(false);
    expect(await (await worker.request(PINNED_PATH, 'bytes=-3')).text()).toBe('789');
  });
});
