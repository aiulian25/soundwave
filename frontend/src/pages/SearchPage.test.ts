import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const server = vi.hoisted(() => ({ audio: vi.fn(), playlists: vi.fn(), channels: vi.fn(), artists: vi.fn() }));
const nothing = vi.hoisted(() => () => ({ default: () => null }));

vi.mock('../api/client', () => ({
  audioAPI: { list: server.audio },
  playlistAPI: { list: server.playlists },
  channelAPI: { list: server.channels },
  artistAPI: { search: server.artists },
}));
// Keys stand in for text, as in the other page tests; the one key read as a list gets a list.
const translate = vi.hoisted(() => (key: string) => (key === 'search.popularSearches' ? [] : key));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: translate }) }));
vi.mock('../components/ArtistExportPicker', nothing);
vi.mock('../components/ScrollToTop', nothing);
vi.mock('../components/TrackActionsMenu', nothing);
vi.mock('../components/NowPlayingIndicator', () => ({ NowPlayingBadge: () => null }));
vi.mock('../context/NowPlayingContext', () => ({ useIsNowPlaying: () => () => false }));

vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);

const { default: SearchPage } = await import('./SearchPage');

const PAGE_SIZE = 50;
const MATCHING_CHANNELS = 53;
const DEBOUNCE_MS = 500;
const SEARCH_PLACEHOLDER = 'search.placeholder';
const CHANNELS_TAB = 'search.tabs.channels';
const LOAD_MORE = 'search.loadMore';
const SEARCH_FAILED = 'search.failed';
const FIRST_TERM = 'alpha';
const SECOND_TERM = 'beta';

const channel = (term: string, number: number) => ({
  id: number,
  channel_id: `UC_${term}_${number}`,
  channel_name: `${term} channel ${number}`,
  channel_thumbnail: number % PAGE_SIZE === 2 ? '' : `/api/channel/UC_${term}_${number}/artwork/`,
  subscribed: true,
});
/** One page of channels for a term, shaped like the server's paginated answer. */
const channelPage = (term: string, page: number) => {
  const start = (page - 1) * PAGE_SIZE;
  const rows = Array.from({ length: Math.min(PAGE_SIZE, MATCHING_CHANNELS - start) }, (_, index) =>
    channel(term, start + index + 1),
  );
  return { data: { data: rows, count: MATCHING_CHANNELS, next: start + PAGE_SIZE < MATCHING_CHANNELS ? page + 1 : null } };
};

describe('searching channels', () => {
  let root: Root;
  let host: HTMLElement;
  let path = '';

  function CurrentPath() {
    path = useLocation().pathname;
    return null;
  }
  const shown = () => host.textContent ?? '';
  const button = (label: string) => [...host.querySelectorAll('button')].find((candidate) => candidate.textContent === label);
  const search = async (term: string) => {
    const input = host.querySelector<HTMLInputElement>(`input[placeholder="${SEARCH_PLACEHOLDER}"]`)!;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, term);
      input.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(DEBOUNCE_MS);
    });
  };
  const openChannelsTab = () => act(async () => button(CHANNELS_TAB)!.click());
  const pressLoadMore = () => act(async () => button(LOAD_MORE)!.click());
  const requestedChannelPages = () => server.channels.mock.calls.map(([params]) => [params.q, params.page]);

  beforeEach(async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    localStorage.clear();
    server.audio.mockReset().mockResolvedValue({ data: { data: [], count: 0, next: null } });
    server.playlists.mockReset().mockResolvedValue({ data: { data: [] } });
    server.artists.mockReset().mockResolvedValue({ data: { data: [] } });
    server.channels.mockReset().mockImplementation(async (params: { q: string; page: number }) => channelPage(params.q, params.page));
    host = document.body.appendChild(document.createElement('div'));
    root = createRoot(host);
    await act(async () => {
      root.render(
        createElement(MemoryRouter, null, createElement(SearchPage, { setCurrentAudio: vi.fn() }), createElement(CurrentPath)),
      );
    });
  });

  afterEach(() => {
    act(() => root.unmount());
    host.remove();
    vi.useRealTimers();
  });

  it('shows local channel art and falls back for absent or failed images on both pages', async () => {
    const probes = new Map<string, HTMLImageElement>();
    const OriginalImage = Image;
    class Probe extends OriginalImage {
      override set src(value: string) {
        probes.set(value, this);
      }
    }
    vi.stubGlobal('Image', Probe);
    const checkRows = async (offset: number) => {
      const rows = host.querySelectorAll('li');
      const url = (number: number) => `/api/channel/UC_alpha_${number}/artwork/`;
      expect(rows[offset].querySelector('img')?.src).toBe(location.origin + url(offset + 1));
      expect(rows[offset + 1].querySelector('img')).toBeNull();
      expect(rows[offset + 1].querySelector('[data-testid="YouTubeIcon"]')).toBeTruthy();
      const failed = rows[offset + 2];
      expect(failed.querySelector('img')?.src).toBe(location.origin + url(offset + 3));
      await act(async () => {
        probes.get(url(offset + 3))!.dispatchEvent(new Event('error'));
      });
      expect(failed.querySelector('img')).toBeNull();
      expect(failed.querySelector('[data-testid="YouTubeIcon"]')).toBeTruthy();
    };
    try {
      await search(FIRST_TERM);
      await checkRows(0);
      await openChannelsTab();
      await checkRows(0);
      await pressLoadMore();
      await checkRows(PAGE_SIZE);
    } finally {
      vi.stubGlobal('Image', OriginalImage);
    }
  });

  it('reaches the last matching channel, each one once, and then offers no more', async () => {
    await search(FIRST_TERM);
    await openChannelsTab();
    expect(shown()).not.toContain(`${FIRST_TERM} channel ${MATCHING_CHANNELS}`);

    await pressLoadMore();

    expect(shown()).toContain(`${FIRST_TERM} channel ${MATCHING_CHANNELS}`);
    const listed = [...host.querySelectorAll('li')].map((row) => row.textContent);
    expect(listed.length).toBe(MATCHING_CHANNELS);
    expect(new Set(listed).size).toBe(MATCHING_CHANNELS);
    expect(requestedChannelPages()).toEqual([[FIRST_TERM, 1], [FIRST_TERM, 2]]);
    expect(button(LOAD_MORE)).toBeUndefined();
  });

  it('asks for the next page once however often the button is pressed while it loads', async () => {
    await search(FIRST_TERM);
    await openChannelsTab();
    let answer = (_: unknown) => {};
    server.channels.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)));

    await pressLoadMore();
    await pressLoadMore();
    await act(async () => answer(channelPage(FIRST_TERM, 2)));

    expect(requestedChannelPages()).toEqual([[FIRST_TERM, 1], [FIRST_TERM, 2]]);
    expect(host.querySelectorAll('li').length).toBe(MATCHING_CHANNELS);
  });

  it('discards a second page that answers after the term has changed', async () => {
    await search(FIRST_TERM);
    await openChannelsTab();
    let answer = (_: unknown) => {};
    server.channels.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)));
    await pressLoadMore();

    await search(SECOND_TERM);
    await act(async () => answer(channelPage(FIRST_TERM, 2)));

    expect(shown()).toContain(`${SECOND_TERM} channel 1`);
    expect(shown()).not.toContain(`${FIRST_TERM} channel`);
  });

  it('says a page failed to load and keeps what was found, so it is not mistaken for no results', async () => {
    await search(FIRST_TERM);
    await openChannelsTab();
    server.channels.mockRejectedValueOnce(new Error('network'));

    await pressLoadMore();

    expect(shown()).toContain(SEARCH_FAILED);
    expect(host.querySelectorAll('li').length).toBe(PAGE_SIZE);
    expect(button(LOAD_MORE)).toBeDefined();
  });

  it.each([
    ['the channels tab', true],
    ['the first results', false],
  ])('opens the chosen channel from %s', async (_, fromChannelsTab) => {
    await search(FIRST_TERM);
    if (fromChannelsTab) await openChannelsTab();

    await act(async () =>
      [...host.querySelectorAll<HTMLElement>('[role="button"]')]
        .find((row) => row.textContent?.includes(`${FIRST_TERM} channel 3`))!
        .click(),
    );

    expect(path).toBe(`/channels/UC_${FIRST_TERM}_3`);
  });
  it('retains a failed song page for retry and deduplicates overlapping rows', async () => {
    const song = (id: number) => ({ id, title: 'Song ' + id, youtube_id: String(id), channel_name: 'Artist' });
    server.audio.mockResolvedValueOnce({ data: { data: [song(1)], count: 2, next: 2 } })
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce({ data: { data: [song(1), song(2)], count: 2, next: null } });
    await search(FIRST_TERM);
    await act(async () => button('search.tabs.songs')!.click());
    await pressLoadMore();
    expect(shown()).toContain(SEARCH_FAILED);
    expect(shown()).toContain('Song 1');
    await pressLoadMore();
    expect(shown()).not.toContain(SEARCH_FAILED);
    expect(shown().match(/Song 1/g)).toHaveLength(1);
    expect(shown()).toContain('Song 2');
    expect(server.audio.mock.calls.map(([params]) => params.page)).toEqual([1, 2, 2]);
  });
});
