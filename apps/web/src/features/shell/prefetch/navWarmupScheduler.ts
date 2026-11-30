import type { NavWarmupQueryDef } from './navWarmupRegistry';

export type WarmupWorkItem = {
  domainId: string;
  query: NavWarmupQueryDef;
};

export type WarmupPrefetchFn = (item: WarmupWorkItem) => Promise<void>;

export type WarmupSchedulerEvent = 'pause' | 'start' | 'complete';

/**
 * Low-priority sequential warm-up: caps concurrency and pauses on navigation or while the
 * active page is still fetching. An in-flight prefetch is left to finish. It shares its
 * cache key with the page, so this scheduler does not cancel it. When it finishes, it
 * may pump the queue if the scheduler is running.
 */
export class NavWarmupScheduler {
  readonly concurrency: number;
  private readonly prefetch: WarmupPrefetchFn;
  private queue: WarmupWorkItem[] = [];
  private paused = true;
  private generation = 0;
  private completedGeneration = -1;
  private inFlight = 0;
  private readonly onEvent?: (event: WarmupSchedulerEvent, reason: string) => void;

  constructor(opts: {
    concurrency?: number;
    prefetch: WarmupPrefetchFn;
    onEvent?: (event: WarmupSchedulerEvent, reason: string) => void;
  }) {
    this.concurrency = opts.concurrency ?? 2;
    this.prefetch = opts.prefetch;
    this.onEvent = opts.onEvent;
  }

  get pausedState(): boolean {
    return this.paused;
  }

  get pendingCount(): number {
    return this.queue.length;
  }

  get activeCount(): number {
    return this.inFlight;
  }

  /**
   * Navigation or a real page read: stop scheduling this generation and drop the queue.
   * In-flight prefetches are left to finish. A pause that is already in effect drops the
   * queue again and does not emit a second event.
   */
  pause(reason = 'unspecified'): void {
    this.queue = [];
    if (this.paused) return;
    this.paused = true;
    this.generation += 1;
    this.onEvent?.('pause', reason);
  }

  /** Resume after idle; does not clear generation (only pause() bumps it). */
  unpause(reason = 'idle'): void {
    if (!this.paused) return;
    this.paused = false;
    this.onEvent?.('start', reason);
  }

  setQueue(items: WarmupWorkItem[]): void {
    this.queue = [...items];
  }

  tryPump(): void {
    if (this.paused) return;
    if (this.queue.length === 0 && this.inFlight === 0) {
      this.noteComplete();
      return;
    }
    while (this.inFlight < this.concurrency && this.queue.length > 0 && !this.paused) {
      const item = this.queue.shift()!;
      this.inFlight += 1;
      void this.prefetch(item)
        .catch(() => {
          /* warm-up is best-effort */
        })
        .finally(() => {
          this.inFlight = Math.max(0, this.inFlight - 1);
          if (!this.paused) this.tryPump();
        });
    }
    this.noteComplete();
  }

  private noteComplete(): void {
    if (this.paused || this.queue.length > 0 || this.inFlight > 0) return;
    // One complete event per generation. A second empty pump does not log it again.
    if (this.completedGeneration === this.generation) return;
    this.completedGeneration = this.generation;
    this.onEvent?.('complete', 'queue empty');
  }
}

export function flattenDomainQueue(
  domains: { id: string; queries: NavWarmupQueryDef[] }[],
  activeDomainId: string | null | undefined,
): WarmupWorkItem[] {
  const items: WarmupWorkItem[] = [];
  for (const d of domains) {
    if (d.id === activeDomainId) continue;
    for (const query of d.queries) {
      items.push({ domainId: d.id, query });
    }
  }
  return items;
}

export function scheduleAfterIdle(callback: () => void, fallbackMs = 120): () => void {
  const win = typeof globalThis !== 'undefined' ? globalThis : undefined;
  if (win && 'requestIdleCallback' in win && typeof win.requestIdleCallback === 'function') {
    const id = win.requestIdleCallback(() => callback(), { timeout: fallbackMs + 400 });
    return () => win.cancelIdleCallback?.(id);
  }
  if (win && typeof win.setTimeout === 'function') {
    const t = win.setTimeout(callback, fallbackMs);
    return () => win.clearTimeout(t);
  }
  callback();
  return () => {};
}