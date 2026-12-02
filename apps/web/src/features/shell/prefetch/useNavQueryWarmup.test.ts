import { QueryClient, QueryObserver } from '@tanstack/react-query';
import { describe, expect, it } from 'vitest';

import { countsTowardWarmupPause } from './useNavQueryWarmup';

describe('countsTowardWarmupPause', () => {
  it('pauses for an ordinary in-flight read', () => {
    expect(countsTowardWarmupPause({ meta: undefined, options: {} })).toBe(true);
  });

  it('ignores the warm-up queries themselves', () => {
    expect(countsTowardWarmupPause({ meta: { navWarmup: true }, options: {} })).toBe(false);
  });

  it('ignores a poll only after its data is already on screen', () => {
    expect(countsTowardWarmupPause({ meta: undefined, options: { refetchInterval: 15_000 } })).toBe(true);
    expect(
      countsTowardWarmupPause({
        meta: undefined,
        options: { refetchInterval: 15_000 },
        state: { data: { ok: true } },
      }),
    ).toBe(false);
    expect(
      countsTowardWarmupPause({
        meta: undefined,
        options: { refetchInterval: () => 2_000 },
        state: { data: { ok: true } },
      }),
    ).toBe(false);
  });

  it('still pauses when a numeric interval is off, and when a poll has not settled', () => {
    expect(countsTowardWarmupPause({ meta: undefined, options: { refetchInterval: false } })).toBe(true);
    expect(countsTowardWarmupPause({ meta: undefined, options: { refetchInterval: 0 } })).toBe(true);
    expect(countsTowardWarmupPause({ meta: undefined, options: { refetchInterval: () => 2_000 } })).toBe(true);
  });

  it('does not pause a poll that has already failed', () => {
    expect(
      countsTowardWarmupPause({
        meta: undefined,
        options: { refetchInterval: 15_000 },
        state: { status: 'error' },
      }),
    ).toBe(false);
  });

  it('still pauses a poll that is retrying its first load', () => {
    expect(
      countsTowardWarmupPause({
        meta: undefined,
        options: { refetchInterval: 15_000 },
        state: { status: 'pending' },
      }),
    ).toBe(true);
  });

  it('reads the interval a real observer copied onto the query', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const observer = new QueryObserver(client, {
      queryKey: ['job'],
      queryFn: async () => ({ ok: true }),
      refetchInterval: 2_000,
    });
    const unsubscribe = observer.subscribe(() => undefined);
    await observer.refetch();
    const query = client.getQueryCache().find({ queryKey: ['job'] });
    expect(query).toBeDefined();
    expect(countsTowardWarmupPause(query!)).toBe(false);
    unsubscribe();
    client.clear();
  });
});
