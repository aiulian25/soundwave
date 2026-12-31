import { DATA_OWNER_KEY, retireAccountRequests } from '../utils/accountRequests';
import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Audio } from '../types';

const stored = vi.hoisted(() => ({ files: [] as unknown[], add: vi.fn(), read: vi.fn(), play: (_file: unknown) => {} }));

vi.mock('../utils/localAudioDB', () => ({
  countUnclaimedFiles: () => Promise.resolve(0),
  LocalAudioDB: class {
    addFiles = stored.add;
    getAll = stored.read;
    updatePlayCount = () => Promise.resolve();
  },
}));
vi.mock('../utils/localFileUrls', () => ({
  localFileUrl: (file: { id: string }) => `blob:local/${file.id}`,
  releaseAllLocalFileUrls: vi.fn(),
  releaseLocalFileUrl: vi.fn(),
}));
vi.mock('../utils/id3Reader', () => ({ extractMetadata: vi.fn(), getAudioDuration: vi.fn() }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key: string, values?: object) => key + (values ? JSON.stringify(values) : "") }) }));
vi.mock('../components/ConfirmDialog', () => ({ useConfirm: () => ({ askToConfirm: vi.fn(), confirmDialog: null }) }));
vi.mock('../components/TrackTable', () => ({
  default: ({ onPlay }: { onPlay: (file: unknown) => void }) => {
    stored.play = onPlay;
    return null;
  },
}));

vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);

const { default: LocalFilesPage } = await import('./LocalFilesPageNew');

const EMBEDDED_COVER = 'data:image/jpeg;base64,AAAA';
const ACCOUNT_ID = 7;

const importedFile = (id: string, coverArt?: string) => ({
  id,
  title: `Title ${id}`,
  artist: 'Artist',
  album: 'Album',
  duration: 180,
  fileSize: 1024,
  mimeType: 'audio/mpeg',
  playCount: 0,
  addedDate: new Date('2026-12-01T00:00:00Z'),
  coverArt,
});
const COVERLESS = importedFile('1-coverless');
const WITH_COVER = importedFile('2-with-cover', EMBEDDED_COVER);

describe('playing imported files', () => {
  let root: Root;
  let host: HTMLElement;
  const setCurrentAudio = vi.fn<(audio: Audio, queue?: Audio[]) => void>();

  const play = async (file: unknown) => {
    await act(async () => stored.play(file));
    return setCurrentAudio.mock.calls[0];
  };

  beforeEach(async () => {
    localStorage.setItem(DATA_OWNER_KEY, String(ACCOUNT_ID));
    stored.files = [COVERLESS, WITH_COVER];
    stored.read.mockResolvedValue(stored.files);
    host = document.createElement('div');
    document.body.appendChild(host);
    root = createRoot(host);
    await act(async () => {
      root.render(createElement(LocalFilesPage, { setCurrentAudio, accountId: ACCOUNT_ID }));
    });
  });

  afterEach(() => {
    act(() => root.unmount());
    localStorage.removeItem(DATA_OWNER_KEY);
    host.remove();
    vi.restoreAllMocks();
    vi.clearAllMocks();
  });

  it('does not resume a retired queue when the play count write finishes', async () => {
    await act(async () => {
      const pending = stored.play(COVERLESS);
      retireAccountRequests();
      await pending;
    });
    expect(setCurrentAudio).not.toHaveBeenCalled();
  });

  it('gives a coverless file no artwork address, in the track and in the queue', async () => {
    const [audio, queue] = await play(COVERLESS);

    expect(audio.thumbnail_url).toBeUndefined();
    expect(audio.cover_art_url).toBeUndefined();
    expect(queue?.[0].thumbnail_url).toBeUndefined();
  });

  it('keeps an embedded cover, on direct play and for the next track in the queue', async () => {
    const [audio] = await play(WITH_COVER);
    expect(audio.thumbnail_url).toBe(EMBEDDED_COVER);
    expect(audio.cover_art_url).toBe(EMBEDDED_COVER);

    setCurrentAudio.mockClear();
    const [, queue] = await play(COVERLESS);
    expect(queue?.[1].thumbnail_url).toBe(EMBEDDED_COVER);
    expect(queue?.[1].cover_art_url).toBe(EMBEDDED_COVER);
  });

  async function select() {
    const picker = vi.spyOn(HTMLInputElement.prototype, 'click').mockImplementation(() => {});
    const button = Array.from(host.querySelectorAll('button')).find(b => b.textContent?.includes('buttons.selectFiles'))!;
    await act(async () => button.click());
    const input = picker.mock.instances[0] as unknown as HTMLInputElement;
    Object.defineProperty(input, 'files', { value: [new File(['a'], 'a.wav', { type: 'audio/wav' })] });
    await act(async () => { await input.onchange!.call(input, { target: input } as unknown as Event); });
    picker.mockRestore();
    expect(button.disabled).toBe(false);
  }

  it('recovers from a rejected write and distinguishes a committed import with a failed refresh', async () => {
    const reader = await import('../utils/id3Reader');
    vi.mocked(reader.extractMetadata).mockResolvedValue({});
    vi.mocked(reader.getAudioDuration).mockResolvedValue(10);
    stored.add.mockRejectedValueOnce(new Error('full'));
    await select();
    expect(host.textContent).toContain('"failed":1');
    stored.read.mockRejectedValueOnce(new Error('refresh'));
    await select();
    expect(host.textContent).toContain('"added":1');
    expect(host.textContent).toContain('refreshFailed');
    expect(stored.add).toHaveBeenCalledTimes(2);
  });

  it('reports all processing failures without an empty write', async () => {
    const reader = await import('../utils/id3Reader');
    vi.mocked(reader.extractMetadata).mockRejectedValueOnce(new Error('broken'));
    await select();
    expect(host.textContent).toContain('"failed":1');
    expect(stored.add).not.toHaveBeenCalled();
  });
});
