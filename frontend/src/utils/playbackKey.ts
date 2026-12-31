import type { Audio } from '../types';

// Preserve numeric server history. Local IDs sharing a timestamp must stay distinct.
export function playbackKey(audio: Pick<Audio, 'id' | 'local_file_id'>): string | number {
  return audio.local_file_id ? `local:${audio.local_file_id}` : audio.id;
}
