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
