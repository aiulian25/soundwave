import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';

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
    document.body.innerHTML = '';
    savedNames.length = 0;
    vi.restoreAllMocks();
  });

  it('saves the stored file unconverted when Original is chosen', async () => {
    await openDialog();

    await press(document.querySelector<HTMLInputElement>(ORIGINAL_CHOICE)!);
    await press(exportButton());

    expect(server.downloadFile).toHaveBeenCalledWith(TRACK_ID);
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
  });
});
