import api, { audioAPI } from '../api/client';
import { captureAccountRequest } from './accountRequests';
import { isSessionRefusal, pause } from './bulkExport';
import { exportFilename } from './exportFilename';

export const ORIGINAL_FORMAT = 'original';
export type ExportFormat = 'mp3' | 'flac' | typeof ORIGINAL_FORMAT;
export type ExportQuality = 'high' | 'medium' | 'low' | 'original';

const CONVERTED_MIME_TYPES = { mp3: 'audio/mpeg', flac: 'audio/flac' };
const WARNINGS_HEADER = 'x-export-warnings';

export interface ExportableTrack {
  youtube_id: string;
  title: string;
  audio_format: string;
}

export interface TrackExportOptions {
  format: ExportFormat;
  quality: ExportQuality;
  embedLyrics: boolean;
  embedArtwork: boolean;
  /** Empty lets the server use the artwork it keeps for the track. */
  artworkId?: number;
  artworkUrl?: string;
}

type ExportAccount = NonNullable<ReturnType<typeof captureAccountRequest>>;

/** Stop and page cleanup can cancel their own work without ending the whole session. */
export function bindExport(account: ExportAccount, local: AbortSignal): ExportAccount {
  const signal = AbortSignal.any([account.signal, local]);
  return { ...account, signal, isCurrent: () => !signal.aborted && account.isCurrent() };
}

export function saveToDevice(blob: Blob, filename: string, account: ExportAccount) {
  // A transport may already have completed when the original session ends.
  if (!account.isCurrent()) throw new DOMException('Export canceled', 'AbortError');
  const url = window.URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  window.URL.revokeObjectURL(url);
}

/** Save stored files one by one, spacing browser prompts as before. */
export async function downloadOriginalTracks(
  tracks: { youtube_id?: string; title: string }[], fallback: string, account: ExportAccount,
) {
  for (const track of tracks) {
    if (!account.isCurrent()) return;
    if (!track.youtube_id) continue;
    try {
      const blob = await audioAPI.downloadFile(track.youtube_id, account.signal);
      saveToDevice(blob, track.title || fallback, account);
      await pause(500, account.signal);
    } catch (error) {
      if (!account.isCurrent() || isSessionRefusal(error)) return;
      console.error(`Failed to download ${track.title}:`, error);
    }
  }
}

/** Saves one track to the device in the chosen format. Returns the server's warning codes. */
export async function exportTrackToDevice(
  track: ExportableTrack, options: TrackExportOptions, account = captureAccountRequest(),
): Promise<{ filename: string; warnings: string[] }> {
  if (!account?.isCurrent()) throw new DOMException('Export canceled', 'AbortError');
  if (options.format === ORIGINAL_FORMAT) {
    const blob = await audioAPI.downloadFile(track.youtube_id, account.signal);
    const filename = `${track.title}.${track.audio_format}`;
    saveToDevice(blob, filename, account);
    return { filename, warnings: [] };
  }

  const response = await api.post(
    `/audio/${track.youtube_id}/export/`,
    {
      format: options.format,
      quality: options.quality,
      embed_lyrics: options.embedLyrics,
      embed_artwork: options.embedArtwork,
      ...(options.embedArtwork && options.artworkId ? { artwork_id: options.artworkId } : {}),
      artwork_url: options.embedArtwork && !options.artworkId ? options.artworkUrl ?? '' : '',
    },
    { responseType: 'blob', signal: account.signal },
  );
  const filename = exportFilename(response.headers['content-disposition'], track.title, options.format);
  saveToDevice(new Blob([response.data], { type: CONVERTED_MIME_TYPES[options.format] }), filename, account);
  const warnings = String(response.headers[WARNINGS_HEADER] ?? '').split(',').map(code => code.trim()).filter(Boolean);
  return { filename, warnings };
}
