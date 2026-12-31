import { act, type ComponentProps } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import api from '../api/client';
import type BulkExportWindow from '../components/BulkExportWindow';
import { DATA_OWNER_KEY, retireAccountRequests } from '../utils/accountRequests';
import { BulkExportProvider, useBulkExport } from './BulkExportContext';

let controls: ComponentProps<typeof BulkExportWindow>;
vi.mock('../components/BulkExportWindow', () => ({
  default: (props: typeof controls) => { controls = props; return null; },
}));

const tracks = ['one', 'two'].map(id => ({ youtube_id: id, title: id, audio_format: 'm4a' }));
const options = { format: 'mp3', quality: 'high', embedLyrics: false, embedArtwork: false } as const;
const file = () => ({ data: new Blob(['sample']), headers: {} });
const post = vi.fn();
const request = vi.fn();
const saved: string[] = [];

function Start({ original }: { original: boolean }) {
  const { startExport } = useBulkExport();
  return <button onClick={() => startExport('Mix', tracks, original ? { ...options, format: 'original' } : options)}>Start</button>;
}

describe('device exports across account changes', () => {
  let root: Root;
  const mount = (original = false) => act(() => root.render(
    <BulkExportProvider><Start original={original} /></BulkExportProvider>,
  ));
  const start = () => act(async () => document.querySelector('button')!.click());
  const advance = () => act(async () => { await vi.advanceTimersByTimeAsync(10_000); });

  beforeEach(() => {
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    localStorage.setItem(DATA_OWNER_KEY, '1');
    vi.spyOn(api, 'get').mockResolvedValue({});
    vi.spyOn(api, 'post').mockImplementation(post.mockReset().mockResolvedValue(file()));
    vi.stubGlobal('fetch', request.mockReset());
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:sample');
    vi.spyOn(URL, 'revokeObjectURL').mockReturnValue();
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
      saved.push(this.download);
    });
    root = createRoot(document.body.appendChild(document.createElement('div')));
  });

  afterEach(() => {
    act(() => root.unmount());
    document.body.innerHTML = '';
    localStorage.removeItem(DATA_OWNER_KEY);
    saved.length = 0;
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it.each(['unmount', 'logout', 'stop'])('cancels a pending retry on %s', async (action) => {
    post.mockRejectedValueOnce(new Error('busy'));
    mount();
    await start();
    expect(post).toHaveBeenCalledTimes(1);
    expect(vi.getTimerCount()).toBeGreaterThan(0);

    if (action === 'unmount') act(() => root.render(null));
    if (action === 'logout') retireAccountRequests();
    if (action === 'stop') act(() => controls.onStop());
    const waiting = vi.getTimerCount();
    await advance();
    expect(post).toHaveBeenCalledTimes(1);
    expect(saved).toEqual([]);
    expect(waiting).toBe(0);
    if (action === 'stop') {
      expect(controls.job.running).toBe(false);
      await act(async () => controls.onRetryFailed());
      expect(saved).toEqual(['one.mp3', 'two.mp3']);
    }
  });

  it('discards a late response when the next account exports matching IDs', async () => {
    let finish!: (value: ReturnType<typeof file>) => void;
    post.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    mount();
    await start();
    const signal = post.mock.calls[0][2].signal;
    retireAccountRequests();
    act(() => root.render(null));
    localStorage.setItem(DATA_OWNER_KEY, '2');
    mount();
    await act(async () => finish(file()));
    expect(saved).toEqual([]);
    expect(post).toHaveBeenCalledTimes(1);
    expect(signal.aborted).toBe(true);

    await start();
    expect(saved).toEqual(['one.mp3', 'two.mp3']);
    expect(post).toHaveBeenCalledTimes(3);
  });

  it('keeps a hidden batch active during same-account navigation', async () => {
    post.mockRejectedValueOnce(new Error('busy'));
    mount();
    await start();
    act(() => controls.onHide());
    act(() => root.render(<BulkExportProvider><div>Other page</div></BulkExportProvider>));
    expect(controls.open).toBe(false);
    act(() => controls.onShow());
    await advance();
    expect(saved).toEqual(['one.mp3', 'two.mp3']);
    expect(controls.job.running).toBe(false);
    expect(post).toHaveBeenCalledTimes(3);
  });

  it.each([401, 403])('ends the whole batch after a conversion returns %i', async (status) => {
    post.mockRejectedValueOnce({ response: { status, data: new Blob(['denied']) } });
    mount();
    await start();
    await advance();
    expect(post).toHaveBeenCalledTimes(1);
    expect(saved).toEqual([]);
    expect(controls.job.running).toBe(false);
  });

  it('stops after a native file request is refused', async () => {
    request.mockResolvedValue(new Response('denied', { status: 403 }));
    mount(true);
    await start();
    await advance();
    expect(request).toHaveBeenCalledTimes(1);
    expect(saved).toEqual([]);
  });

  it('does not start a file request if logout interrupts the cookie check', async () => {
    let finish!: () => void;
    vi.mocked(api.get).mockReturnValueOnce(new Promise(resolve => { finish = () => resolve({}); }));
    request.mockResolvedValue(new Response('sample'));
    mount(true);
    await start();
    expect(api.get).toHaveBeenCalledTimes(1);
    retireAccountRequests();
    await act(async () => finish());
    await advance();
    expect(request).not.toHaveBeenCalled();
    expect(saved).toEqual([]);
  });
});
