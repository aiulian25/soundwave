import { describe, expect, it } from 'vitest';
import { exportFilename } from './exportFilename';

describe('export download filenames', () => {
  it('uses Django’s UTF-8 name instead of reconstructing an oversized title', () => {
    const name = '音'.repeat(83) + 'AB.zip';
    const header = `attachment; filename*=utf-8''${encodeURIComponent(name)}`;
    expect(exportFilename(header, '音'.repeat(100), 'zip')).toBe(name);
  });

  it('keeps quoted names and prefers the encoded name when both are present', () => {
    const quoted = 'attachment; filename="Track Name.flac"';
    expect(exportFilename(quoted, 'Other', 'flac')).toBe('Track Name.flac');
    expect(exportFilename(`${quoted}; filename*=UTF-8''Caf%C3%A9%20mix.flac`, 'Other', 'flac')).toBe('Café mix.flac');
  });

  it('keeps a usable fallback for missing or malformed headers', () => {
    expect(exportFilename(undefined, 'Title', 'mp3')).toBe('Title.mp3');
    expect(exportFilename("attachment; filename*=utf-8''%E9", 'Title', 'mp3')).toBe('Title.mp3');
    expect(exportFilename(undefined, '音'.repeat(100), 'flac')).toBe('audio.flac');
    expect(exportFilename(undefined, '音'.repeat(100), 'zip')).toBe('playlist.zip');
  });
});
