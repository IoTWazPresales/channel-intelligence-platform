/**
 * How a dashboard tile waits, tries again and reports a failure. A slow tile keeps its loading state, is asked for once
 * more by itself, and then says in plain words that it did not load. The server's own error text never reaches a tile.
 */

import { apiErrorStatus, safeDisplayError } from '@/lib/api';

/** One try may take this long. The server shares identical requests, so a second try joins a load still running. */
export const TILE_TRY_MS = 30_000;

export const TILE_SLOW_TEXT = 'This is taking longer than usual. Try again in a moment.';
export const TILE_FAILED_TEXT = 'This could not be loaded. Try again in a moment.';

function isTimeout(e: unknown): boolean {
  return Boolean(e) && typeof e === 'object' && (e as { name?: unknown }).name === 'TimeoutError';
}

/** A refusal (4xx) says something about the request: asking again gives the same answer. */
export function tileRetry(failureCount: number, error: unknown): boolean {
  const status = apiErrorStatus(error);
  return failureCount < 1 && !(status != null && status >= 400 && status < 500);
}

/** The query's own cancel plus the time limit of one try. */
export function tileSignal(signal: AbortSignal | undefined, ms = TILE_TRY_MS): AbortSignal | undefined {
  if (typeof AbortSignal.timeout !== 'function' || typeof AbortSignal.any !== 'function') return signal;
  const limit = AbortSignal.timeout(ms);
  return signal ? AbortSignal.any([signal, limit]) : limit;
}

export function tileErrorText(error: unknown): string {
  if (isTimeout(error)) return TILE_SLOW_TEXT;
  const status = apiErrorStatus(error);
  if (status === 503 || status === 504) return TILE_SLOW_TEXT;
  if (status != null && status >= 500) return TILE_FAILED_TEXT;
  // fetch itself failed: no connection, or the server went away mid-answer.
  if (error instanceof TypeError) return TILE_FAILED_TEXT;
  return safeDisplayError(error);
}
