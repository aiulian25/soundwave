import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { DATA_OWNER_KEY, retireAccountRequests } from '../utils/accountRequests';

const server = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), downloadFile: vi.fn() }));

vi.mock('../api/client', () => ({
  default: { get: server.get, post: server.post },
  audioAPI: { downloadFile: server.downloadFile },
}));
vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);

const { default: DownloadDialog } = await import('./DownloadDialog');

const TRACK_ID = 'track-1';
const EXPORT_BUTTON = 'downloadDialog.actions.exportAs';
const ORIGINAL_CHOICE = 'input[type="radio"][value="original"]';

describe('export track dialog', () => {
  let root: Root;
  const savedNames: string[] = [];

  const press = (element: HTMLElement) => act(async () => element.click());
  const exportButton = () =>
    [...document.querySelectorAll('button')].find((candidate) => candidate.textContent === EXPORT_BUTTON)!;

  const openDialog = async () => {
    localStorage.setItem(DATA_OWNER_KEY, '1');
    server.get.mockResolvedValue({
      data: { title: 'Sample', artist: 'Band', current_format: 'm4a', artwork_sources: [], has_lyrics: false },
    });
    server.post.mockReset().mockResolvedValue({ data: new Blob(), headers: {} });
    server.downloadFile.mockReset().mockResolvedValue(new Blob());
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:saved');
    vi.spyOn(URL, 'revokeObjectURL').mockReturnValue();
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
      savedNames.push(this.download);
    });
    root = createRoot(document.body.appendChild(document.createElement('div')));
    await act(async () => root.render(createElement(DownloadDialog, { open: true, onClose: vi.fn(), youtubeId: TRACK_ID })));
  };

  afterEach(() => {
    act(() => root.unmount());
    localStorage.removeItem(DATA_OWNER_KEY);
    document.body.innerHTML = '';
    savedNames.length = 0;
    vi.restoreAllMocks();
  });

  const switchTo = (youtubeId: string) => act(async () =>
    root.render(createElement(DownloadDialog, { open: true, onClose: vi.fn(), youtubeId })),
  );
  const first = { title: 'First', current_format: 'm4a', has_artwork: true, artwork_sources: [{ id: 11, url: '/api/audio/A/artwork/11/', label: 'First cover' }] };
  const second = { title: 'Second', current_format: 'flac', artwork_sources: [] };

  it.each([false, true])('uses only the second track even when the first arrives late (%s)', async late => {
    await openDialog();
    let finish!: () => void;
    const held = new Promise(resolve => { finish = () => resolve({ data: first }); });
    server.get.mockReturnValueOnce(late ? held : Promise.resolve({ data: first }));
    await switchTo('A');
    if (!late) {
      server.post.mockResolvedValueOnce({ data: new Blob(), headers: { 'x-export-warnings': 'missing' } });
      await press(exportButton());
      expect(server.post).toHaveBeenLastCalledWith('/audio/A/export/', expect.objectContaining({ artwork_id: 11, artwork_url: '' }), expect.anything());
      expect(document.body.textContent).toContain('downloadDialog.warnings.missing');
      savedNames.length = 0;
    }
    server.get.mockResolvedValueOnce({ data: second });
    await switchTo('B');
    await act(async () => finish());
    expect(document.body.textContent).not.toContain('downloadDialog.warnings.missing');
    await press(exportButton());
    expect(server.post).toHaveBeenLastCalledWith('/audio/B/export/', expect.objectContaining({ artwork_url: '' }), expect.anything());
    await press(document.querySelector<HTMLInputElement>(ORIGINAL_CHOICE)!);
    await press(exportButton());
    expect(savedNames).toEqual(['Second.mp3', 'Second.flac']);
  });

  it('cannot export the new track using old options when loading fails', async () => {
    await openDialog();
    server.get.mockRejectedValueOnce(new Error('offline'));
    await switchTo('B');
    expect(exportButton().disabled).toBe(true);
    expect(document.body.textContent).not.toContain('Sample');
    await press(exportButton());
    expect(server.post).not.toHaveBeenCalled();
    expect(server.downloadFile).not.toHaveBeenCalled();
  });

  it('saves the stored file unconverted when Original is chosen', async () => {
    await openDialog();

    await press(document.querySelector<HTMLInputElement>(ORIGINAL_CHOICE)!);
    await press(exportButton());

    expect(server.downloadFile.mock.calls.map(([id]) => id)).toEqual([TRACK_ID]);
    expect(server.post).not.toHaveBeenCalled();
    expect(savedNames).toEqual(['Sample.m4a']);
  });

  it('converts on the server for the other formats', async () => {
    await openDialog();

    await press(exportButton());

    expect(server.post).toHaveBeenCalledWith(
      `/audio/${TRACK_ID}/export/`, expect.objectContaining({ format: 'mp3' }), expect.anything(),
    );
    expect(server.downloadFile).not.toHaveBeenCalled();
    expect(savedNames).toEqual(['Sample.mp3']);
  });

  it.each(['original', 'mp3'])('discards a late %s file even if the same account signs back in', async (format) => {
    await openDialog();
    let deliver!: (data: Blob) => void;
    // The transport still resolves, even when the request was aborted.
    const pending = new Promise<Blob>((resolve) => { deliver = resolve; });
    if (format === 'original') {
      await press(document.querySelector<HTMLInputElement>(ORIGINAL_CHOICE)!);
      server.downloadFile.mockReturnValueOnce(pending);
    } else {
      server.post.mockReturnValueOnce(pending.then((data) => ({ data, headers: {} })));
    }
    await press(exportButton());
    const signal = format === 'original' ? server.downloadFile.mock.calls[0][1] : server.post.mock.calls[0][2].signal;

    retireAccountRequests();
    localStorage.removeItem(DATA_OWNER_KEY);
    localStorage.setItem(DATA_OWNER_KEY, '1');
    await act(async () => deliver(new Blob(['previous session'])));

    expect(savedNames).toEqual([]);
    expect(URL.createObjectURL).not.toHaveBeenCalled();
    expect(signal).toMatchObject({ aborted: true });
  });
});
