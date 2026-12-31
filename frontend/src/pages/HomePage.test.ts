import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const server = vi.hoisted(() => ({ homepage: vi.fn() }));

vi.mock('../api/client', () => ({ statsAPI: { homepage: server.homepage, clearContinueListening: vi.fn() } }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock('../utils/pwa', () => ({ pwaManager: { forceUpdate: vi.fn() } }));

vi.mock('../context/AddMusicContext', () => ({ useAddMusic: () => vi.fn() }));
vi.mock('../context/NowPlayingContext', () => ({ useIsNowPlaying: () => () => false }));
vi.mock('../components/NowPlayingIndicator', () => ({ NowPlayingBadge: () => null }));

vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);

const WORKING_COVER = 'https://images.example/cover.jpg';
const BROKEN_COVER = 'https://images.example/gone.jpg';
const MISSING_FILE = 'placeholder';
const FALLBACK_ICON = '[data-testid="MusicNoteIcon"]';
const SECTIONS = ['continue_listening', 'made_for_you', 'recently_played', 'recently_added'] as const;

/** Stands in for the browser's image loader: one address fails, every other one loads. */
class ImageLoader {
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  set src(address: string) {
    queueMicrotask(() => (address === BROKEN_COVER ? this.onerror?.() : this.onload?.()));
  }
}
vi.stubGlobal('Image', ImageLoader);

const { default: HomePage } = await import('./HomePage');

const track = (id: number, thumbnail_url: string) => ({
  id,
  youtube_id: `track-${id}`,
  title: `Track ${id}`,
  artist: 'Artist',
  channel_name: 'Artist',
  duration: 200,
  thumbnail_url,
  position: 10,
  time_left: 190,
  progress_percent: 5,
  last_played: '2026-12-01T00:00:00Z',
  played_at: '2026-12-01T00:00:00Z',
  added_at: '2026-12-01T00:00:00Z',
  tag: 'FOR_YOU',
  reason: '',
});
/** The same single track in every section of the page. */
const homepageWith = (thumbnail_url: string) => ({
  data: Object.fromEntries(SECTIONS.map((section, index) => [section, [track(index + 1, thumbnail_url)]])),
});

describe('artwork on the home page', () => {
  let root: Root;
  let host: HTMLElement;

  const show = async (thumbnail_url: string) => {
    server.homepage.mockResolvedValue(homepageWith(thumbnail_url));
    await act(async () => {
      root.render(createElement(MemoryRouter, null, createElement(HomePage, { setCurrentAudio: vi.fn() })));
    });
    await act(async () => {});
  };
  const images = () => Array.from(host.querySelectorAll('img'));

  beforeEach(() => {
    host = document.createElement('div');
    document.body.appendChild(host);
    root = createRoot(host);
  });

  afterEach(() => {
    act(() => root.unmount());
    host.remove();
    vi.clearAllMocks();
  });

  it('shows the music note on every tile of a track with no artwork', async () => {
    await show('');

    expect(host.querySelectorAll(FALLBACK_ICON)).toHaveLength(SECTIONS.length);
    expect(images()).toHaveLength(0);
    expect(host.innerHTML).not.toContain(MISSING_FILE);
  });

  it('shows the music note when the artwork does not load', async () => {
    await show(BROKEN_COVER);

    expect(host.querySelectorAll(FALLBACK_ICON)).toHaveLength(SECTIONS.length);
    expect(images()).toHaveLength(0);
  });

  it('shows the artwork when there is one', async () => {
    await show(WORKING_COVER);

    expect(images().map((image) => image.getAttribute('src'))).toEqual(SECTIONS.map(() => WORKING_COVER));
    expect(host.querySelectorAll(FALLBACK_ICON)).toHaveLength(0);
  });

  it('offers retry after a failed read and recovers without an empty invitation', async () => {
    server.homepage.mockRejectedValueOnce(new Error('offline'));
    await show(WORKING_COVER);
    const retry = Array.from(host.querySelectorAll('button')).find(b => b.textContent === 'readFailure.retry');
    expect(retry).toBeDefined();
    expect(host.textContent).not.toContain('addMusic.title');
    await act(async () => retry!.click());
    expect(host.textContent).toContain('Track 1');
    expect(host.textContent).not.toContain('readFailure.retry');
  });

  it('attaches once after delayed load and clearing progress, then removes the gesture', async () => {
    const { pwaManager } = await import('../utils/pwa');
    host.style.overflowY = 'auto';
    let resolve!: (value: ReturnType<typeof homepageWith>) => void;
    server.homepage.mockReturnValueOnce(new Promise(done => { resolve = done; }));
    await show(WORKING_COVER);
    expect(host.querySelector('[data-testid="home-root"]')).toBeNull();
    await act(async () => resolve(homepageWith(WORKING_COVER)));
    const pull = async (distance: number) => {
      await act(async () => {
        for (const [name, clientY] of [['touchstart', 0], ['touchmove', distance], ['touchend', distance]] as const) {
          host.dispatchEvent(Object.assign(new Event(name, { cancelable: true }), { touches: [{ clientY }] }));
        }
      });
    };
    await pull(100);
    host.scrollTop = 20;
    await pull(180);
    expect(pwaManager.forceUpdate).not.toHaveBeenCalled();
    host.scrollTop = 0;
    await pull(180);
    expect(pwaManager.forceUpdate).toHaveBeenCalledTimes(1);
    const clear = Array.from(host.querySelectorAll('p')).find(node => node.textContent === 'home.actions.clear')!;
    await act(async () => clear.click());
    expect(server.homepage).toHaveBeenCalledTimes(2);
    await pull(180);
    expect(pwaManager.forceUpdate).toHaveBeenCalledTimes(2);
    await act(async () => root.render(null));
    await pull(180);
    expect(pwaManager.forceUpdate).toHaveBeenCalledTimes(2);
  });
});
