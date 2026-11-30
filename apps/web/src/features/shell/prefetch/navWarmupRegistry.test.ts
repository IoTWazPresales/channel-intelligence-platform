import { QueryClient, QueryObserver } from '@tanstack/react-query';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { supplyOverviewQueryKey, supplyOverviewQueryOptions } from '@/features/supply-inbound/supplyQueryOptions';

import { prefetchNavWarmupQuery } from './navWarmupRegistry';

/**
 * The supply overview query reads its cancel signal. TanStack Query aborts that
 * in-flight fetch when the last observer leaves. Navigation mounts the page and
 * drops it again before the route settles. The warm-up observer has to outlive
 * that gap or the page starts a second request.
 */
describe('prefetchNavWarmupQuery supply overview', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('reuses the in-flight overview when the page observer drops and returns', async () => {
    let resolveBody: (body: string) => void = () => {};
    const gate = new Promise<string>((resolve) => {
      resolveBody = resolve;
    });
    const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => {
      const signal = init?.signal;
      const body = await new Promise<string>((resolve, reject) => {
        let settled = false;
        const finish = (value: string) => {
          if (settled) return;
          settled = true;
          signal?.removeEventListener('abort', onAbort);
          resolve(value);
        };
        const onAbort = () => {
          if (settled) return;
          settled = true;
          reject(new DOMException('The operation was aborted.', 'AbortError'));
        };
        if (signal?.aborted) {
          onAbort();
          return;
        }
        signal?.addEventListener('abort', onAbort);
        void gate.then(finish);
      });
      return new Response(body, { status: 200, headers: { 'Content-Type': 'application/json' } });
    });
    vi.stubGlobal('fetch', fetchMock);

    const client = new QueryClient({
      defaultOptions: {
        queries: { retry: false, staleTime: 60_000, gcTime: 30 * 60_000, refetchOnWindowFocus: false },
      },
    });
    const pending = prefetchNavWarmupQuery(client, supplyOverviewQueryOptions());
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(String(fetchMock.mock.calls[0][0])).toContain('/api/v1/supply/overview');

    const dropped = new QueryObserver(client, supplyOverviewQueryOptions());
    const stopDropped = dropped.subscribe(() => undefined);
    stopDropped();

    const returned = new QueryObserver(client, supplyOverviewQueryOptions());
    const stopReturned = returned.subscribe(() => undefined);
    expect(fetchMock).toHaveBeenCalledTimes(1);

    resolveBody(JSON.stringify({ open_lines: 4, data_unavailable: false }));
    await pending;

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(client.getQueryData(supplyOverviewQueryKey)).toMatchObject({ open_lines: 4 });
    expect(returned.getCurrentResult().data).toMatchObject({ open_lines: 4 });

    stopReturned();
    client.clear();
  });
});
