const MAX_FILENAME_BYTES = 255;

/** Django sends quoted ASCII names or percent-encoded UTF-8 names for these downloads. */
export function downloadFilename(disposition: string | undefined): string | undefined {
  let name = disposition?.match(/(?:^|;)\s*filename="([^"]+)"/i)?.[1];
  const encoded = disposition?.match(/(?:^|;)\s*filename\*=utf-8''([^;]+)/i)?.[1];
  if (encoded) {
    try {
      name = decodeURIComponent(encoded);
    } catch (error) {
      if (!(error instanceof URIError)) throw error;
      // Keep the quoted name or title if the encoded value is malformed.
    }
  }

  return name;
}

export function exportFilename(disposition: string | undefined, title: string, format: 'mp3' | 'flac' | 'zip'): string {
  const candidate = downloadFilename(disposition) || `${title}.${format}`;
  if (new TextEncoder().encode(candidate).length <= MAX_FILENAME_BYTES) return candidate;
  return format === 'zip' ? 'playlist.zip' : `audio.${format}`;
}
