import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import api, { downloadAPI } from './client';

describe.each(['retry', 'ignore'] as const)('failed downloads · %s', action => {
  const originalAdapter = api.defaults.adapter;
  const requests: unknown[] = [];

  beforeEach(() => {
    // Inspect the actual JSON after Axios serialization without sending a request.
    api.defaults.adapter = async config => {
      requests.push([config.method, config.url, JSON.parse(config.data)]);
      return { config, status: 200, statusText: 'OK', headers: {}, data: {} };
    };
  });

  afterEach(() => {
    api.defaults.adapter = originalAdapter;
    requests.length = 0;
  });

  it('sends a single ID and reserves the empty body for zero arguments', async () => {
    await downloadAPI[action](42);
    await downloadAPI[action]();
    expect(requests).toEqual([
      ['post', `/download/${action}/`, { id: 42 }],
      ['post', `/download/${action}/`, {}],
    ]);
  });

  it.each([0, -1, 1.5, NaN, Infinity, Number.MAX_SAFE_INTEGER + 1, null, false, '', '7', undefined])(
    'refuses a supplied %s before it can reach the queue',
    async id => {
      await expect(downloadAPI[action](id as number)).rejects.toThrow();
      expect(requests).toEqual([]);
    },
  );
});
