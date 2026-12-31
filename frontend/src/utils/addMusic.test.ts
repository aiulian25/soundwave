import { beforeEach, describe, expect, it, vi } from 'vitest';

const server = vi.hoisted(() => ({ subscribe: vi.fn(), create: vi.fn(), add: vi.fn() }));

vi.mock('../api/client', () => ({
  channelAPI: { subscribe: server.subscribe },
  playlistAPI: { create: server.create },
  downloadAPI: { add: server.add },
}));

const { addMusic } = await import('./addMusic');
const { pendingSubscriptions } = await import('./subscriptionRequests');

const CHANNEL_LINK = 'https://www.youtube.com/@someone';
const PLAYLIST_LINK = 'https://www.youtube.com/playlist?list=PL_some_list';

describe('adding a channel or playlist link', () => {
  beforeEach(() => {
    localStorage.clear();
    server.subscribe.mockReset().mockResolvedValue({ data: { request_id: 'channel-request' } });
    server.create.mockReset().mockResolvedValue({ data: { request_id: 'playlist-request' } });
  });

  it('reports a request, not a subscription, and remembers the request to follow up', async () => {
    expect(await addMusic({ kind: 'channel', url: CHANNEL_LINK })).toBe('subscriptionRequested');
    expect(await addMusic({ kind: 'playlist', url: PLAYLIST_LINK })).toBe('subscriptionRequested');

    expect(pendingSubscriptions().map(({ requestId, kind, link }) => ({ requestId, kind, link }))).toEqual([
      { requestId: 'channel-request', kind: 'channel', link: CHANNEL_LINK },
      { requestId: 'playlist-request', kind: 'playlist', link: PLAYLIST_LINK },
    ]);
  });

  it('follows up nothing when the server names no request', async () => {
    server.subscribe.mockResolvedValue({ data: {} });

    expect(await addMusic({ kind: 'channel', url: CHANNEL_LINK })).toBe('subscriptionRequested');
    expect(pendingSubscriptions()).toEqual([]);
  });
});
