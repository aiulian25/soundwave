import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, expect, it, vi } from 'vitest';
import type { Audio } from '../types';
import { audioCache } from '../utils/audioCache';
import { useStreamUrl } from './useStreamUrl';

vi.mock('../utils/audioCache', () => ({ audioCache: { isAvailableOffline: vi.fn() } }));
afterEach(() => vi.unstubAllGlobals());

it.each([
  [false, '/media/', ''],
  [false, '/media/restored.flac', '/media/restored.flac'],
  [true, '', '/api/audio/X/download/'],
] as const)('rechecks stale paths while preserving pins (%s, %s)', async (pinned, url, expected) => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.mocked(audioCache.isAvailableOffline).mockResolvedValue(pinned);
  const fetchPlayer = vi.fn(async () => Response.json({ stream_url: url }));
  vi.stubGlobal('fetch', fetchPlayer);
  const audio = { id: 1, youtube_id: 'X', downloaded: false, file_path: 'gone.flac' } as Audio;
  function Player() {
    const result = useStreamUrl(audio, false);
    return result.loadingStream ? 'loading' : result.streamUrl;
  }
  const node = document.createElement('div');
  const root = createRoot(node);
  try {
    await act(async () => root.render(createElement(Player)));
    expect(node.textContent).toBe(expected);
    expect(fetchPlayer).toHaveBeenCalledTimes(pinned ? 0 : 1);
  } finally {
    act(() => root.unmount());
  }
});
