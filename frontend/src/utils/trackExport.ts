import api, { audioAPI } from '../api/client';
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
  artworkUrl?: string;
}

function saveToDevice(blob: Blob, filename: string) {
  const url = window.URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  window.URL.revokeObjectURL(url);
}

/** Saves one track to the device in the chosen format. Returns the server's warning codes. */
export async function exportTrackToDevice(track: ExportableTrack, options: TrackExportOptions): Promise<string[]> {
  if (options.format === ORIGINAL_FORMAT) {
    saveToDevice(await audioAPI.downloadFile(track.youtube_id), `${track.title}.${track.audio_format}`);
    return [];
  }

  const response = await api.post(
    `/audio/${track.youtube_id}/export/`,
    {
      format: options.format,
      quality: options.quality,
      embed_lyrics: options.embedLyrics,
      embed_artwork: options.embedArtwork,
      artwork_url: options.embedArtwork ? options.artworkUrl ?? '' : '',
    },
    { responseType: 'blob' },
  );
  const filename = exportFilename(response.headers['content-disposition'], track.title, options.format);
  saveToDevice(new Blob([response.data], { type: CONVERTED_MIME_TYPES[options.format] }), filename);
  return (response.headers[WARNINGS_HEADER] ?? '').split(',').filter(Boolean);
}
