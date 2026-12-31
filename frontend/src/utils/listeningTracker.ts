/**
 * Measures one play of one track from how far playback really moved, so buffering (position
 * stands still) and seeks (position jumps) add nothing, however long they take.
 */

// A larger step needs confirmation from the browser's played ranges.
const LARGEST_PLAYBACK_STEP_SECONDS = 2;
export const MIN_RECORDED_SECONDS = 10;

function playedSeconds(ranges?: TimeRanges): number {
  if (!ranges) return 0;
  let seconds = 0;
  for (let i = 0; i < ranges.length; i++) seconds += ranges.end(i) - ranges.start(i);
  return seconds;
}

function coversStep(ranges: TimeRanges | undefined, from: number, to: number): boolean {
  if (!ranges) return false;
  for (let i = 0; i < ranges.length; i++) {
    if (ranges.start(i) <= from && ranges.end(i) >= to) return true;
  }
  return false;
}

export interface ListeningSample {
  youtube_id: string;
  duration_listened: number;
}

export interface FinishedPlay extends ListeningSample {
  completed: boolean;
}

export class ListeningTracker {
  private youtubeId: string | null = null;
  private listenedSeconds = 0;
  private lastPosition: number | null = null;
  private playedAtStart = 0;

  begin(youtubeId: string, played?: TimeRanges): void {
    this.youtubeId = youtubeId;
    this.listenedSeconds = 0;
    this.lastPosition = null;
    // Repeating on the same element preserves the previous play's ranges.
    this.playedAtStart = playedSeconds(played);
  }

  // The first update can arrive late and the last one can precede a seek or skip.
  // Ranges cover those gaps but merge replays, so keep the larger measurement.
  private confirmPlayed(played?: TimeRanges): void {
    this.listenedSeconds = Math.max(this.listenedSeconds, playedSeconds(played) - this.playedAtStart);
  }

  observePosition(position: number, played?: TimeRanges): void {
    if (this.lastPosition !== null) {
      const step = position - this.lastPosition;
      // Seeking resets the anchor. A delayed tick during a replay can span
      // several seconds without expanding the browser's existing ranges.
      if (step > 0 && (step <= LARGEST_PLAYBACK_STEP_SECONDS || coversStep(played, this.lastPosition, position))) {
        this.listenedSeconds += step;
      }
    }
    this.lastPosition = position;
    this.confirmPlayed(played);
  }

  /** The next position is measured from here, so even a short seek adds nothing. */
  observeSeek(position: number, played?: TimeRanges): void {
    this.lastPosition = position;
    this.confirmPlayed(played);
  }

  /** Radio needs even short skips, without ending the statistics event. */
  sample(played?: TimeRanges): ListeningSample | null {
    if (!this.youtubeId) return null;
    this.confirmPlayed(played);
    return { youtube_id: this.youtubeId, duration_listened: Math.floor(this.listenedSeconds) };
  }

  /** Ends the play. Returns what to record, or null if it was too short to count. */
  finish(completed: boolean, played?: TimeRanges): FinishedPlay | null {
    const sample = this.sample(played);
    this.youtubeId = null;
    this.listenedSeconds = 0;
    this.lastPosition = null;

    if (!sample || sample.duration_listened < MIN_RECORDED_SECONDS) return null;
    return { ...sample, completed };
  }
}
