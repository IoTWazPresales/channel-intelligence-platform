import { describe, expect, it } from 'vitest';

import { TILE_FAILED_TEXT, TILE_SLOW_TEXT, tileErrorText, tileRetry, tileSignal } from './tileQuery';

const http = (status: number, message: string) => Object.assign(new Error(message), { status });

describe('tile queries', () => {
  it('tries once more by itself, but not after a refusal', () => {
    const slow = new DOMException('signal timed out', 'TimeoutError');
    expect(tileRetry(0, slow)).toBe(true);
    expect(tileRetry(1, slow)).toBe(false);
    expect(tileRetry(0, http(500, 'x'))).toBe(true);
    expect(tileRetry(0, http(403, 'x'))).toBe(false);
  });

  it('never shows the server’s own error text', () => {
    expect(tileErrorText(new DOMException('signal timed out', 'TimeoutError'))).toBe(TILE_SLOW_TEXT);
    expect(tileErrorText(http(503, 'Request failed (503)'))).toBe(TILE_SLOW_TEXT);
    expect(tileErrorText(http(500, 'Request failed (500): Internal Server Error'))).toBe(TILE_FAILED_TEXT);
    expect(tileErrorText(new TypeError('Failed to fetch'))).toBe(TILE_FAILED_TEXT);
    expect(tileErrorText(http(403, 'You do not have access.'))).toBe('You do not have access.');
  });

  it('keeps the query’s own cancel next to the time limit', () => {
    const c = new AbortController();
    const signal = tileSignal(c.signal, 60_000);
    expect(signal?.aborted).toBe(false);
    c.abort();
    expect(signal?.aborted).toBe(true);
  });
});
