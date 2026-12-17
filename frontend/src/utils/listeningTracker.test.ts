import { describe, expect, it } from 'vitest';
import { ListeningTracker, MIN_RECORDED_SECONDS } from './listeningTracker';

function playFor(tracker: ListeningTracker, seconds: number, from = 0) {
  for (let position = from; position <= from + seconds; position += 0.25) tracker.observePosition(position);
}

function played(...ranges: [number, number][]): TimeRanges {
  return { length: ranges.length, start: i => ranges[i][0], end: i => ranges[i][1] };
}

describe('ListeningTracker', () => {
  it('keeps the first and last fractions of a listen when a seek runs between updates', () => {
    const tracker = new ListeningTracker();
    tracker.begin('X');
    for (const time of [1.637, 2.705, 3.745, 4.745, 5.785, 6.979, 8.017, 9.065, 10.065, 11.242]) {
      tracker.observePosition(time, played([0, time]));
    }
    tracker.observeSeek(72.105, played([0, 12.105]));
    tracker.observePosition(72.105, played([0, 12.105]));
    expect(tracker.finish(false)).toEqual({ youtube_id: 'X', duration_listened: 12, completed: false });
  });

  it('recovers delayed updates, excluding the unplayed gap and any buffering', () => {
    const tracker = new ListeningTracker();
    tracker.begin('X');
    tracker.observePosition(3, played([0, 3]));
    tracker.observePosition(8, played([0, 8]));
    tracker.observePosition(68, played([0, 8]));
    tracker.observePosition(68, played([0, 8]));
    tracker.observePosition(72, played([0, 8], [68, 72]));
    expect(tracker.finish(false)?.duration_listened).toBe(12);
  });

  it('counts a replayed section once more even when played ranges overlap', () => {
    const tracker = new ListeningTracker();
    tracker.begin('X');
    tracker.observePosition(8, played([0, 8]));
    tracker.observeSeek(0, played([0, 8]));
    for (let time = 1; time <= 4; time++) tracker.observePosition(time, played([0, 8]));
    expect(tracker.finish(false)?.duration_listened).toBe(12);
  });

  it('keeps a replay across delayed updates without counting seeks inside a played range', () => {
    const tracker = new ListeningTracker();
    const ranges = played([0, 8]);
    tracker.begin('X');
    tracker.observePosition(8, ranges);
    tracker.observeSeek(0, ranges);
    tracker.observePosition(4, ranges);
    tracker.observeSeek(7, ranges);
    tracker.observePosition(7, ranges);
    expect(tracker.finish(false)?.duration_listened).toBe(12);
  });

  it('starts a fresh play on a reused element without inheriting earlier ranges', () => {
    const tracker = new ListeningTracker();
    tracker.begin('X', played([0, 120]));
    tracker.observeSeek(0, played([0, 120]));
    tracker.observePosition(1, played([0, 120]));
    expect(tracker.finish(false, played([0, 120]))).toBeNull();

    tracker.begin('X', played([0, 20]));
    expect(tracker.finish(false, played([0, 30]))?.duration_listened).toBe(10);
  });

  it('uses the final range at the recording threshold without rounding up a short listen', () => {
    const tracker = new ListeningTracker();
    tracker.begin('X');
    expect(tracker.finish(false, played([80, 89.99]))).toBeNull();
    tracker.begin('X');
    expect(tracker.finish(true, played([80, 90]))?.duration_listened).toBe(10);
  });

  it('a partial listen is recorded with what was heard', () => {
    const tracker = new ListeningTracker();
    tracker.begin('X');
    playFor(tracker, 20);

    expect(tracker.finish(false)).toEqual({ youtube_id: 'X', duration_listened: 20, completed: false });
  });

  it('a very short listen is not a play', () => {
    const tracker = new ListeningTracker();
    tracker.begin('X');
    playFor(tracker, MIN_RECORDED_SECONDS - 1);

    expect(tracker.finish(false)).toBeNull();
  });

  it('buffering adds nothing, however long it lasts', () => {
    const tracker = new ListeningTracker();
    tracker.begin('X');
    playFor(tracker, 5);
    for (let tick = 0; tick < 1000; tick += 1) tracker.observePosition(5);

    expect(tracker.finish(false)).toBeNull();
  });

  it('seek distance adds nothing, forward or back', () => {
    const tracker = new ListeningTracker();
    tracker.begin('X');
    playFor(tracker, 6);
    tracker.observePosition(150);
    playFor(tracker, 3, 150);
    tracker.observePosition(0);
    playFor(tracker, 3);

    expect(tracker.finish(false)?.duration_listened).toBe(12);
  });

  it('a small step back takes nothing away', () => {
    const tracker = new ListeningTracker();
    tracker.begin('X');
    playFor(tracker, 12);
    tracker.observePosition(11);

    expect(tracker.finish(false)?.duration_listened).toBe(12);
  });

  it('a short seek reported by the element adds nothing', () => {
    const tracker = new ListeningTracker();
    tracker.begin('X');
    playFor(tracker, 9);
    tracker.observeSeek(10.5);
    tracker.observePosition(10.5);

    expect(tracker.finish(false)).toBeNull();
  });

  it('finishing twice records once', () => {
    const tracker = new ListeningTracker();
    tracker.begin('X');
    playFor(tracker, 20);

    expect(tracker.finish(true)).not.toBeNull();
    expect(tracker.finish(false)).toBeNull();
  });

  it('each begin is a new play, so repeat-one gives separate plays', () => {
    const tracker = new ListeningTracker();
    tracker.begin('X');
    playFor(tracker, 20);
    expect(tracker.finish(true)?.duration_listened).toBe(20);

    tracker.begin('X');
    playFor(tracker, 20);
    expect(tracker.finish(true)?.duration_listened).toBe(20);
  });

  it('the jump back to the start of a new play adds nothing', () => {
    const tracker = new ListeningTracker();
    tracker.begin('X');
    playFor(tracker, 20, 100);
    tracker.finish(true);
    tracker.begin('X');
    tracker.observePosition(0);

    expect(tracker.finish(false)).toBeNull();
  });
});
