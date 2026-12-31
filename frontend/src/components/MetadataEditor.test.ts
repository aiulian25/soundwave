import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Audio } from '../types';

const server = vi.hoisted(() => ({ autoFetchMetadata: vi.fn(), searchMetadata: vi.fn(), applyMetadata: vi.fn() }));

vi.mock('../api/client', () => ({ audioAPI: server }));

vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);

const { default: MetadataEditor } = await import('./MetadataEditor');

const AUTO_FETCH = 'metadataEditor.actions.autoFetchBestMatch';
const FOUND_MATCH = 'metadataEditor.messages.foundMatch';
const NOTHING_FOUND = 'metadataEditor.errors.noMetadataFound';
const NOT_SURE = 'metadataEditor.errors.lowConfidence';
const FETCH_FAILED = 'metadataEditor.errors.autoFetchFailed';
const STORED = { id: 1, youtube_id: 'abc12345678', title: 'Song', channel_name: 'Chan', artist: 'Stored artist', album: 'Stored album' } as Audio;
const MATCHED = { ...STORED, artist: 'Matched artist', album: 'Matched album' } as Audio;

describe('auto-fetching metadata', () => {
  let root: Root;
  const onUpdate = vi.fn();

  const show = (audio: Audio) =>
    act(async () => {
      root.render(createElement(MetadataEditor, { audio, open: true, onClose: vi.fn(), onUpdate }));
    });
  const shown = () => document.body.textContent ?? '';
  const pressAutoFetch = () =>
    act(async () =>
      [...document.querySelectorAll('button')].find((button) => button.textContent === AUTO_FETCH)!.click(),
    );

  beforeEach(async () => {
    onUpdate.mockReset();
    server.autoFetchMetadata.mockReset();
    root = createRoot(document.body.appendChild(document.createElement('div')));
    await show(STORED);
  });

  afterEach(() => {
    act(() => root.unmount());
    document.body.innerHTML = '';
  });

  it.each(['metadataEditor.sections.track', 'metadataEditor.sections.currentMetadata'])(
    'shows the heading %s with no fixed English word beside it',
    (heading) => {
      const headings = [...document.querySelectorAll('h6')].map((element) => element.textContent);

      expect(headings).toContain(heading);
    },
  );

  it('does not truncate a fractional year before saving', async () => {
    const click = (name: string) => act(async () => {
      [...document.querySelectorAll('button')].find(button => button.textContent === name)!.click();
    });
    server.applyMetadata.mockResolvedValue({ data: { audio: STORED } });
    await click('metadataEditor.actions.editManually');
    const year = document.querySelector<HTMLInputElement>('input[type="number"]')!;
    const setYear = (value: string) => act(() => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(year, value);
      year.dispatchEvent(new Event('input', { bubbles: true }));
    });
    setYear('2001.5');
    await click('metadataEditor.actions.saveChanges');
    expect(server.applyMetadata).not.toHaveBeenCalled();
    expect(shown()).toContain('metadataEditor.errors.saveFailed');
    setYear('');
    await click('metadataEditor.actions.saveChanges');
    expect(server.applyMetadata).toHaveBeenCalledWith(STORED.youtube_id, expect.objectContaining({ year: null }));
  });

  it.each([503, 504])('shows retry feedback for %i', async (status) => {
    server.autoFetchMetadata.mockRejectedValueOnce({ response: { status } });
    await pressAutoFetch();
    expect(onUpdate).not.toHaveBeenCalled();
    expect(shown()).toContain(status === 504 ? 'provider.timeout' : 'provider.unavailable');
  });

  it('says nothing was found, and updates nothing', async () => {
    server.autoFetchMetadata.mockResolvedValue({ data: { outcome: 'no_match', audio: STORED } });

    await pressAutoFetch();

    expect(shown()).toContain(NOTHING_FOUND);
    expect(shown()).not.toContain(FOUND_MATCH);
    expect(onUpdate).not.toHaveBeenCalled();
  });

  it('says the closest match is not certain enough, and updates nothing', async () => {
    server.autoFetchMetadata.mockResolvedValue({
      data: { outcome: 'low_confidence', audio: STORED, best_match: { title: 'Other', artist: 'Someone', confidence: 0.3 } },
    });

    await pressAutoFetch();

    expect(shown()).toContain(NOT_SURE);
    expect(shown()).not.toContain(FOUND_MATCH);
    expect(onUpdate).not.toHaveBeenCalled();
  });

  it('keeps a partial save warning after the catalog updates', async () => {
    server.autoFetchMetadata.mockResolvedValue({ data: { outcome: 'applied', audio: MATCHED, tag_status: 'failed' } });
    await pressAutoFetch();
    await show({ ...MATCHED });
    expect(onUpdate.mock.calls).toEqual([[MATCHED]]);
    expect(shown()).toContain('metadataEditor.errors.tagsFailed');
    expect(shown()).not.toContain(FOUND_MATCH);
  });

  it('reports an applied match once, and keeps saying so when the parent passes the updated track back', async () => {
    server.autoFetchMetadata.mockResolvedValue({ data: { outcome: 'applied', audio: MATCHED } });

    await pressAutoFetch();
    await show({ ...MATCHED });

    expect(onUpdate.mock.calls).toEqual([[MATCHED]]);
    expect(shown()).toContain(FOUND_MATCH);
  });

  it('keeps a request that failed apart from a search that found nothing', async () => {
    server.autoFetchMetadata.mockRejectedValue(new Error('network'));

    await pressAutoFetch();

    expect(shown()).toContain(FETCH_FAILED);
    expect(shown()).not.toContain(NOTHING_FOUND);
    expect(onUpdate).not.toHaveBeenCalled();
  });

  const other = { ...STORED, id: 2, youtube_id: 'second', title: 'Second track' };
  it.each(['success', 'failure'])('retires delayed auto-fetch %s after changing tracks', async outcome => {
    let finish!: () => void;
    server.autoFetchMetadata.mockReturnValueOnce(new Promise((resolve, reject) => {
      finish = () => outcome === 'success'
        ? resolve({ data: { outcome: 'applied', audio: MATCHED } }) : reject(new Error('old'));
    }));
    await pressAutoFetch();
    await show(other);
    await act(async () => finish());
    expect(onUpdate).not.toHaveBeenCalled();
    expect(shown()).not.toContain(FOUND_MATCH);
    expect(shown()).not.toContain(FETCH_FAILED);
    expect(shown()).toContain(AUTO_FETCH);
  });

  const search = () => act(async () => {
    [...document.querySelectorAll('button')].find(b => b.textContent === 'metadataEditor.actions.search')!.click();
  });
  const matches = (title: string) => ({ data: { results: [{ title, musicbrainz_id: title, confidence: 1 }] } });
  it('keeps newest query and binds apply to the current track, even across dialog reopen', async () => {
    let finish!: (data: unknown) => void;
    server.searchMetadata.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    await search();
    await show(other);
    const input = document.querySelector<HTMLInputElement>('input')!;
    act(() => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, 'changed');
      input.dispatchEvent(new Event('input', { bubbles: true }));
    });
    server.searchMetadata.mockResolvedValueOnce(matches('New match'));
    await search();
    await act(async () => finish(matches('Stale match')));
    expect(shown()).not.toContain('Stale match');
    expect(shown()).toContain('New match');
    server.applyMetadata.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    await act(async () => document.querySelector<HTMLButtonElement>('li button')!.click());
    expect(server.applyMetadata).toHaveBeenLastCalledWith('second', { musicbrainz_id: 'New match' });
    await act(async () => root.render(createElement(MetadataEditor, { audio: other, open: false, onClose: vi.fn(), onUpdate })));
    await show(other);
    await act(async () => finish({ data: { audio: other } }));
    expect(onUpdate).not.toHaveBeenCalled();
    expect(shown()).not.toContain('New match');
  });

  it('ignores a late same-track search after editing the query and clears matches on failure', async () => {
    let finish!: (data: unknown) => void;
    server.searchMetadata.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    await search();
    const input = document.querySelector<HTMLInputElement>('input')!;
    act(() => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, 'new query');
      input.dispatchEvent(new Event('input', { bubbles: true }));
    });
    server.searchMetadata.mockResolvedValueOnce(matches('New match'));
    await search();
    await act(async () => finish(matches('Late match')));
    expect(shown()).toContain('New match');
    expect(shown()).not.toContain('Late match');
    server.searchMetadata.mockRejectedValueOnce({ response: { status: 503 } });
    await search();
    expect(shown()).not.toContain('New match');
    expect(shown()).toContain('provider.unavailable');
  });
});
