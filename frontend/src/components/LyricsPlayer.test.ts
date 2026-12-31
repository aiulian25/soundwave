import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { beginLogout, claimBrowserData, dataOwner, finishLogout } from '../utils/accountData';

const server = vi.hoisted(() => ({ get: vi.fn(), delete: vi.fn(), post: vi.fn() }));
// Deliberately share one store and ignore cancellation in the transport. Any write from a
// retired request would overwrite the new login's copy of the same video.
const offline = vi.hoisted(() => {
  const rows = new Map<string, unknown>();
  return {
    rows,
    getLyrics: async (id: string) => rows.get(id),
    saveLyrics: async (id: string, data: unknown) => { rows.set(id, data); },
    removeLyrics: vi.fn(async (id: string) => { rows.delete(id); }),
    clearAllData: async () => rows.clear(),
  };
});
const nothing = vi.hoisted(() => () => ({ default: () => null }));

vi.mock('../api/client', () => ({
  default: server,
  audioAPI: {
    getLyrics: (id: string, signal?: AbortSignal) => server.get(`/audio/${id}/lyrics/`, { signal }),
    deleteLyrics: (id: string, signal?: AbortSignal) => server.delete(`/audio/${id}/lyrics/`, { signal }),
    uploadLrcFile: (id: string, file: File, signal?: AbortSignal) =>
      server.post(`/audio/${id}/lyrics/upload/`, file, { signal }),
  },
}));
vi.mock('../utils/offlineStorage', () => ({ offlineStorage: offline }));
vi.mock('../utils/audioCache', () => ({ audioCache: { forgetLyricsResponse: vi.fn() } }));
vi.mock('../utils/pwa', () => ({ pwaManager: { clearAccountCaches: async () => {} } }));
vi.mock('../context/SettingsContext', () => ({ useSettings: () => ({ settings: {} }) }));
vi.mock('./LyricsTimingEditor', nothing);
vi.mock('./TrackDetails', () => ({ default: () => null, hasTrackDetails: () => false }));

vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);

const { default: LyricsPlayer } = await import('./LyricsPlayer');

const TRACK_ID = 'abc12345678';
const OTHER_TRACK_ID = 'zyx98765432';
const REGISTERED_DELETE_ROUTE = `/audio/${TRACK_ID}/lyrics/`;
const SUGGESTIONS_ROUTE = `/audio/${TRACK_ID}/lyrics/suggestions/`;
const FIND_DIFFERENT = 'lyrics.actions.findDifferentLyrics';
const CLEAR_AND_SEARCH = 'lyrics.actions.clearAndSearch';
const SEARCH_FOR_LYRICS = 'lyrics.actions.searchForLyrics';
const NO_LYRICS = 'lyrics.empty.noLyrics';
const DELETE_FAILED = 'lyrics.errors.deleteFailed';
const WORDS = 'the saved words';
const OTHER_WORDS = 'words of the next track';

const saved = (audioId: string, words: string, isInstrumental = false) => ({
  audio_id: audioId,
  audio_title: 'Track',
  synced_lyrics: '',
  plain_lyrics: words,
  is_instrumental: isInstrumental,
  source: 'manual',
  language: 'en',
  has_lyrics: Boolean(words),
  is_synced: false,
  display_lyrics: words,
  fetch_attempted: true,
  fetch_attempts: 1,
  last_error: '',
});

function heldResponse() {
  let resolve!: (response: unknown) => void;
  const pending = new Promise(done => { resolve = done; });
  return { pending, release: (response: unknown) => act(async () => resolve(response)) };
}

describe('lyrics and offline copies', () => {
  let root: Root;
  let panel: HTMLElement;

  const button = (label: string) =>
    [...document.querySelectorAll('button')].find(
      (candidate) => candidate.textContent === label || candidate.title === label,
    )!;
  const press = (label: string) => act(async () => button(label).click());
  const shown = () => document.body.textContent;
  const show = (youtubeId: string) =>
    act(async () => {
      root.render(createElement(LyricsPlayer, { youtubeId, currentTime: 0 }));
    });
  const requestedRoutes = (calls: unknown[][]) => calls.map(([route]) => route);

  beforeEach(async () => {
    localStorage.clear();
    await claimBrowserData(1);
    offline.removeLyrics.mockClear();
    server.delete.mockReset().mockResolvedValue({ status: 204 });
    server.get.mockReset();
    server.post.mockReset();
    panel = document.body.appendChild(document.createElement('div'));
    root = createRoot(panel);
  });

  afterEach(() => {
    act(() => root.unmount());
    panel.remove();
    localStorage.clear();
    vi.restoreAllMocks();
  });

  const openPanel = async (stored: ReturnType<typeof saved>) => {
    server.get.mockImplementation(async (route: string) => {
      if (route.includes('/suggestions/')) return { data: { suggestions: [] } };
      return { data: route.includes(OTHER_TRACK_ID) ? saved(OTHER_TRACK_ID, OTHER_WORDS) : stored };
    });
    await show(TRACK_ID);
  };

  const nextCopy = saved(TRACK_ID, 'words saved by the new session');
  const signOutAndReturn = async (owner = 2) => {
    const logout = beginLogout();
    act(() => root.render(null));
    await finishLogout(logout, async () => true);
    expect(offline.rows.size).toBe(0);
    await claimBrowserData(owner);
    expect(dataOwner()).toBe(String(owner));
    offline.rows.set(TRACK_ID, nextCopy);
  };

  it.each([503, 504])('shows retry feedback for %i', async (status) => {
    await openPanel(saved(TRACK_ID, WORDS));
    server.get.mockRejectedValueOnce({ response: { status } });
    await press(FIND_DIFFERENT);
    expect(shown()).not.toContain('lyrics.search.noSuggestionsLoaded');
    expect(shown()).toContain(status === 504 ? 'provider.timeout' : 'provider.unavailable');
  });

  it('keeps the current copy and skips suggestions during a provider outage', async () => {
    await openPanel(saved(TRACK_ID, WORDS));
    server.post.mockResolvedValueOnce({ data: { last_error: 'unavailable', has_lyrics: false } });
    await press('lyrics.actions.refreshLyrics');
    expect(shown()).toContain(WORDS);
    expect(shown()).toContain('lyrics.errors.fetchFailed');
    expect(requestedRoutes(server.get.mock.calls)).not.toContain(SUGGESTIONS_ROUTE);
  });

  it('removes the words at the registered route, drops the offline copy and looks for suggestions', async () => {
    await openPanel(saved(TRACK_ID, WORDS));
    expect(shown()).toContain(WORDS);

    await press(FIND_DIFFERENT);
    await press(CLEAR_AND_SEARCH);

    expect(requestedRoutes(server.delete.mock.calls)).toEqual([REGISTERED_DELETE_ROUTE]);
    expect(offline.removeLyrics).toHaveBeenCalledOnce();
    expect(offline.rows.has(TRACK_ID)).toBe(false);
    expect(requestedRoutes(server.get.mock.calls)).toContain(SUGGESTIONS_ROUTE);
    expect(shown()).toContain(NO_LYRICS);
    expect(shown()).not.toContain(WORDS);
  });

  it('does the same from the search button of a track marked instrumental', async () => {
    await openPanel(saved(TRACK_ID, '', true));

    await press(SEARCH_FOR_LYRICS);

    expect(requestedRoutes(server.delete.mock.calls)).toEqual([REGISTERED_DELETE_ROUTE]);
    expect(offline.removeLyrics).toHaveBeenCalledOnce();
    expect(offline.rows.has(TRACK_ID)).toBe(false);
    expect(shown()).toContain(NO_LYRICS);
  });

  it('reports a refused delete and leaves the offline copy in place', async () => {
    await openPanel(saved(TRACK_ID, WORDS));
    server.delete.mockRejectedValue({ response: { status: 500, data: {} } });

    await press(FIND_DIFFERENT);
    await press(CLEAR_AND_SEARCH);

    expect(shown()).toContain(DELETE_FAILED);
    expect(offline.removeLyrics).not.toHaveBeenCalled();
    expect(offline.rows.get(TRACK_ID)).toEqual(saved(TRACK_ID, WORDS));
    expect(shown()).not.toContain(NO_LYRICS);
  });

  it('leaves the next track alone when the track changes while the delete is in flight', async () => {
    await openPanel(saved(TRACK_ID, WORDS));
    const reply = heldResponse();
    server.delete.mockReturnValueOnce(reply.pending);

    await press(FIND_DIFFERENT);
    await press(CLEAR_AND_SEARCH);
    await show(OTHER_TRACK_ID);
    await reply.release({ status: 204 });

    expect(shown()).toContain(OTHER_WORDS);
    expect(shown()).not.toContain(NO_LYRICS);
    expect(offline.rows.has(TRACK_ID)).toBe(false);
    expect(offline.rows.get(OTHER_TRACK_ID)).toEqual(saved(OTHER_TRACK_ID, OTHER_WORDS));
  });

  it('keeps the original track’s completed edit when the same listener changes tracks', async () => {
    await openPanel(saved(TRACK_ID, WORDS));
    const reply = heldResponse();
    server.post.mockReturnValueOnce(reply.pending);
    await press('lyrics.actions.refreshLyrics');
    await show(OTHER_TRACK_ID);
    const edited = saved(TRACK_ID, 'updated words');
    await reply.release({ data: edited });
    expect(offline.rows.get(TRACK_ID)).toEqual(edited);
    expect(shown()).toContain(OTHER_WORDS);
    expect(shown()).not.toContain(edited.plain_lyrics);
  });

  it.each(['initial read', 'background refresh'])('retires an outstanding %s on logout', async kind => {
    const reply = heldResponse();
    if (kind === 'background refresh') offline.rows.set(TRACK_ID, saved(TRACK_ID, 'cached text'));
    server.get.mockReturnValueOnce(reply.pending);
    await show(TRACK_ID);
    if (kind === 'background refresh') expect(shown()).toContain('cached text');
    expect(requestedRoutes(server.get.mock.calls)).toEqual([REGISTERED_DELETE_ROUTE]);
    const signal = server.get.mock.calls[0][1]?.signal;
    await signOutAndReturn();
    await reply.release({ data: saved(TRACK_ID, WORDS) });
    expect(offline.rows.get(TRACK_ID)).toEqual(nextCopy);
    expect(signal?.aborted).toBe(true);
  });

  it.each(['delete', 'fetch', 'apply', 'upload'])('ignores a late %s for the previous account', async operation => {
    await openPanel(saved(TRACK_ID, WORDS));
    const reply = heldResponse();
    const submit = operation === 'delete' ? server.delete : server.post;
    submit.mockReturnValueOnce(reply.pending);
    if (operation === 'delete') {
      await press(FIND_DIFFERENT);
      await press(CLEAR_AND_SEARCH);
    } else if (operation === 'fetch') {
      await press('lyrics.actions.refreshLyrics');
    } else if (operation === 'apply') {
      const suggestion = { id: 8, track_name: 'Track', plain_lyrics: WORDS, duration: 60 };
      server.get.mockResolvedValueOnce({ data: { suggestions: [suggestion] } });
      await press(FIND_DIFFERENT);
      await press('lyrics.actions.use');
    } else {
      const input = panel.querySelector('input[type=file]')!;
      Object.defineProperty(input, 'files', { value: [new File(['[00:01.00]test'], 'test.lrc')] });
      await act(async () => { input.dispatchEvent(new Event('change', { bubbles: true })); });
    }
    expect(submit).toHaveBeenCalledOnce();
    const signal = submit.mock.lastCall?.[operation === 'delete' ? 1 : 2]?.signal;
    await signOutAndReturn();
    await reply.release({ status: 200, data: saved(TRACK_ID, WORDS) });
    expect(offline.rows.get(TRACK_ID)).toEqual(nextCopy);
    expect(signal?.aborted).toBe(true);
  });

  it.each(['current', 'different', 'same account signed in again'])('only delivers the attachment for the original login (%s)', async login => {
    await openPanel(saved(TRACK_ID, WORDS));
    const save = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:lyrics');
    vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
    const reply = heldResponse();
    server.get.mockReturnValueOnce(reply.pending);
    await press('lyrics.actions.downloadLyrics');
    await act(async () => document.querySelector<HTMLElement>('[role=menuitem]')!.click());
    expect(requestedRoutes(server.get.mock.calls)).toContain(`/audio/${TRACK_ID}/lyrics/download/?type=txt`);
    const signal = server.get.mock.lastCall?.[1]?.signal;
    if (login !== 'current') await signOutAndReturn(login === 'different' ? 2 : 1);
    await reply.release({ headers: {}, data: new Blob([WORDS]) });
    expect(save).toHaveBeenCalledTimes(login === 'current' ? 1 : 0);
    if (login !== 'current') expect(signal?.aborted).toBe(true);
  });

  const suggestion = (text: string) => ({ data: { suggestions: [
    { id: 7, track_name: text, plain_lyrics: text, duration: 60 },
  ] } });

  it('isolates reversed searches and submits only the new track’s words', async () => {
    await openPanel(saved(TRACK_ID, WORDS));
    const old = heldResponse();
    server.get.mockReturnValueOnce(old.pending);
    await press(FIND_DIFFERENT);
    await show(OTHER_TRACK_ID);
    server.get.mockResolvedValueOnce(suggestion('Current match'));
    await press(FIND_DIFFERENT);
    await old.release(suggestion('Wrong match'));
    expect(shown()).not.toContain('Wrong match');
    expect(shown()).toContain('Current match');
    server.post.mockResolvedValueOnce({ data: saved(OTHER_TRACK_ID, 'Current match') });
    await press('lyrics.actions.use');
    expect(server.post).toHaveBeenCalledWith(`/audio/${OTHER_TRACK_ID}/lyrics/apply/`,
      expect.objectContaining({ plain_lyrics: 'Current match' }), expect.anything());
  });

  it('retires an old suggestion search when the query changes, including after failure', async () => {
    await openPanel(saved(TRACK_ID, WORDS));
    const old = heldResponse();
    server.get.mockReturnValueOnce(old.pending);
    await press(FIND_DIFFERENT);
    const input = panel.querySelector<HTMLInputElement>('form input')!;
    act(() => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, 'new');
      input.dispatchEvent(new Event('input', { bubbles: true }));
    });
    server.get.mockResolvedValueOnce(suggestion('New result'));
    await act(async () => { input.form!.dispatchEvent(new Event('submit', { bubbles: true })); });
    await old.release(suggestion('Late result'));
    expect(shown()).toContain('New result');
    expect(shown()).not.toContain('Late result');
    server.get.mockRejectedValueOnce({ response: { status: 503 } });
    await act(async () => { input.form!.dispatchEvent(new Event('submit', { bubbles: true })); });
    expect(shown()).not.toContain('New result');
    expect(shown()).toContain('provider.unavailable');
  });

  it('resets plain selection for a synced-only track', async () => {
    await openPanel({ ...saved(TRACK_ID, WORDS), is_synced: true, synced_lyrics: '[00:01.00]first' });
    await press('lyrics.tabs.plainText');
    server.get.mockResolvedValueOnce({ data: {
      ...saved(OTHER_TRACK_ID, ''), is_synced: true, has_lyrics: true, synced_lyrics: '[00:01.00]second',
    } });
    await show(OTHER_TRACK_ID);
    expect(shown()).toContain('second');
  });

  it('does not show a delayed deletion failure on the next track', async () => {
    await openPanel(saved(TRACK_ID, WORDS));
    let fail!: () => void;
    server.delete.mockReturnValueOnce(new Promise((_, reject) => { fail = () => reject(new Error()); }));
    await press(FIND_DIFFERENT);
    await press(CLEAR_AND_SEARCH);
    await show(OTHER_TRACK_ID);
    await act(async () => fail());
    expect(shown()).toContain(OTHER_WORDS);
    expect(shown()).not.toContain(DELETE_FAILED);
  });
});
