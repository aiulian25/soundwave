import type { LocalAudioFile } from './localAudioDB';

// Keep URLs across page navigation for the running player. Release them on file removal or account retirement.
const urlsByFileId = new Map<string, string>();

export function localFileUrl(localFile: LocalAudioFile): string {
  if (!localFile.file) return '';

  const existing = urlsByFileId.get(localFile.id);
  if (existing) return existing;

  const url = URL.createObjectURL(localFile.file);
  urlsByFileId.set(localFile.id, url);
  return url;
}

export function releaseLocalFileUrl(fileId: string): void {
  const url = urlsByFileId.get(fileId);
  if (!url) return;

  URL.revokeObjectURL(url);
  urlsByFileId.delete(fileId);
}

export function releaseAllLocalFileUrls(): void {
  [...urlsByFileId.keys()].forEach(releaseLocalFileUrl);
}
