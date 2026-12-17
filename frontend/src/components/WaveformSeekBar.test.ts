import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import WaveformSeekBar from './WaveformSeekBar';

describe('WaveformSeekBar', () => {
  let root: Root;
  let heights: number[];
  let resize: () => void;
  const clearRect = vi.fn(() => { heights = []; });
  const disconnect = vi.fn();
  const noop = () => {};

  function render(duration: number, streamUrl?: string, currentTime = 0) {
    act(() => root.render(createElement(WaveformSeekBar, {
      duration, streamUrl, currentTime, onSeek: noop, onSeekCommitted: noop,
    })));
    return heights;
  }

  beforeEach(() => {
    heights = [];
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    vi.stubGlobal('ResizeObserver', class {
      constructor(callback: () => void) { resize = callback; }
      observe = noop;
      disconnect = disconnect;
    });
    vi.spyOn(HTMLCanvasElement.prototype, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 500, 48));
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
      clearRect, setTransform: noop, beginPath: noop, fill: noop,
      createLinearGradient: () => ({ addColorStop: noop }),
      roundRect: (_x: number, _y: number, _width: number, height: number) => heights.push(height),
    } as unknown as CanvasRenderingContext2D);
    root = createRoot(document.createElement('div'));
  });

  afterEach(() => {
    act(() => root.unmount());
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    vi.clearAllMocks();
  });

  it('keeps the painted bars across URL changes and redraws for playback progress', () => {
    const initial = render(240);
    expect(initial).toHaveLength(100);
    clearRect.mockClear();
    for (let i = 0; i < 250; i++) render(240, `blob:track-${i}`);
    expect(clearRect).toHaveBeenCalledTimes(0);
    expect(render(240, 'blob:track-249', 120)).toEqual(initial);
    expect(clearRect).toHaveBeenCalled();
  });

  it('uses a corrected duration even when the URL stays the same, including on resize', () => {
    const original = render(75, 'blob:corrected');
    const corrected = render(300, 'blob:corrected');
    expect(corrected).not.toEqual(original);
    clearRect.mockClear();
    resize();
    expect(clearRect).toHaveBeenCalled();
    expect(heights).toEqual(corrected);
    act(() => root.render(null));
    expect(render(300)).toEqual(corrected);
  });

  it('preserves the 180-second fallback and releases the observer on unmount', () => {
    const fallback = render(0, 'blob:loading');
    expect(fallback).toHaveLength(100);
    act(() => root.render(null));
    expect(disconnect).toHaveBeenCalledOnce();
    expect(render(180)).toEqual(fallback);
    expect(render(90, 'blob:loading')).not.toEqual(fallback);
  });
});
