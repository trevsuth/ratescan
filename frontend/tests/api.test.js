import { act, cleanup, renderHook, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';

import { api, usePoll } from '../src/api.js';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it.each([
  [413, 'PDFs must be 30 MB or smaller.'],
  [502, 'RateScan could not reach the API.'],
])('explains HTTP %s even when the proxy returns no JSON', async (status, message) => {
  vi.stubGlobal('fetch', vi.fn(async () => new Response('Proxy response', { status })));
  await expect(api('/scans')).rejects.toThrow(message);
});

it('reports polling failures to the mounted caller', async () => {
  const load = vi.fn().mockRejectedValue(new Error('Offline'));
  const onData = vi.fn();
  const onError = vi.fn();
  renderHook(() => usePoll(load, 'fixture', 0, onData, onError));
  await waitFor(() => expect(onError).toHaveBeenCalledWith('Offline'));
  expect(onData).not.toHaveBeenCalled();
});

it.each(['resolve', 'reject'])('ignores a request that settles after unmount (%s)', async outcome => {
  const request = Promise.withResolvers();
  const onData = vi.fn();
  const onError = vi.fn();
  const { unmount } = renderHook(() => usePoll(() => request.promise, 'fixture', 0, onData, onError));
  unmount();
  await act(async () => request[outcome](new Error('Finished after cleanup')));
  expect(onData).not.toHaveBeenCalled();
  expect(onError).not.toHaveBeenCalled();
});
