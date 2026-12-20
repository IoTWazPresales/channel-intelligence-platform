import { describe, expect, it } from 'vitest';

import { proposeFromPreview } from './proposeFromPreview';

describe('proposeFromPreview', () => {
  it('starts a preview, waits until it is scored, then applies that plan', async () => {
    const calls: string[] = [];
    let polls = 0;
    const result = await proposeFromPreview(
      {
        post: async <T>(path: string) => {
          calls.push(`POST ${path}`);
          if (path.endsWith('/previews')) return { preview_id: 'p1', status: 'queued' } as T;
          return { auto: 2, queued: [{ id: 'r' }], prices: 2, dropped: 0 } as T;
        },
        get: async <T>(path: string) => {
          calls.push(`GET ${path}`);
          polls += 1;
          return (polls < 2
            ? { status: 'queued', error: null }
            : { status: 'done', error: null }) as T;
        },
        wait: async () => {},
      },
      { attempts: 5, waitMs: 0 },
    );
    expect(result.auto).toBe(2);
    expect(result.prices).toBe(2);
    expect(calls).toEqual([
      'POST /api/v1/listing-capture/competition/previews',
      'GET /api/v1/listing-capture/competition/previews/p1',
      'GET /api/v1/listing-capture/competition/previews/p1',
      'POST /api/v1/listing-capture/competition/previews/p1/apply',
    ]);
    expect(calls.join(' ')).not.toContain('/competition/mappings/propose');
  });

  it('keeps polling after two minutes and then applies', async () => {
    let polls = 0;
    const progress: string[] = [];
    const result = await proposeFromPreview(
      {
        post: async <T>(path: string) => {
          if (path.endsWith('/previews')) return { preview_id: 'p3', status: 'queued' } as T;
          return { auto: 1, queued: [], prices: 1, dropped: 0 } as T;
        },
        get: async <T>() => {
          polls += 1;
          return (polls < 3
            ? { status: 'running', error: null, progress: { done: polls, total: 4, phase: 'reading' } }
            : { status: 'done', error: null, progress: { done: 4, total: 4, phase: 'done' } }) as T;
        },
        wait: async () => {},
        now: () => 10_000,
      },
      { waitMs: 0, onProgress: (update) => progress.push(`${update.phase}:${update.done}/${update.total}`) },
    );
    expect(result.auto).toBe(1);
    expect(polls).toBe(3);
    expect(progress).toContain('reading:1/4');
  });

  it('shows a stall when progress stops changing', async () => {
    let now = 0;
    await expect(
      proposeFromPreview(
        {
          post: async <T>() => ({ preview_id: 'p4', status: 'queued' }) as T,
          get: async <T>() => ({ status: 'queued', progress: { done: 0, total: 0, phase: 'queued' } }) as T,
          wait: async () => {
            now += 1000;
          },
          now: () => now,
        },
        { waitMs: 0, stallMs: 2000 },
      ),
    ).rejects.toThrow('stopped reporting progress');
  });

  it('does not apply when the preview fails', async () => {
    const calls: string[] = [];
    await expect(
      proposeFromPreview(
        {
          post: async <T>(path: string) => {
            calls.push(`POST ${path}`);
            return { preview_id: 'p2', status: 'queued' } as T;
          },
          get: async <T>() => ({ status: 'failed', error: 'live_fetch_off' }) as T,
          wait: async () => {},
        },
        { attempts: 3, waitMs: 0 },
      ),
    ).rejects.toThrow('live_fetch_off');
    expect(calls.some((call) => call.includes('/apply'))).toBe(false);
  });
});
