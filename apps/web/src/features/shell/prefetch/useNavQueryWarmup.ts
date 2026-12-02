'use client';

import { type Query, useIsFetching, useQueryClient } from '@tanstack/react-query';
import { usePathname, useSearchParams, useRouter } from 'next/navigation';
import { useEffect, useMemo, useRef } from 'react';

import { railNavGroups } from '@/features/shell/navConfig';
import { activeNavGroup } from '@/features/shell/navPageChrome';
import { useCurrentUser } from '@/features/shell/useCurrentUser';
import { myAccountsChoice } from '@/lib/myAccounts';

import {
  navWarmupDomainsForRole,
  prefetchNavWarmupQuery,
  type NavWarmupQueryDef,
} from './navWarmupRegistry';
import {
  flattenDomainQueue,
  NavWarmupScheduler,
  scheduleAfterIdle,
} from './navWarmupScheduler';

function isNavWarmupMeta(meta: unknown): boolean {
  return Boolean(meta && typeof meta === 'object' && (meta as { navWarmup?: boolean }).navWarmup);
}

type IntervalFn = (query: Query) => number | false | undefined;

/**
 * A fetching query pauses the warm-up, except a background poll that has already settled.
 * Once that poll has data or has failed, later fetches of the same query are ignored too,
 * including a reload after a save and a reload when the window regains focus.
 * The first fetch of a polling query still pauses: that fetch is the page's first paint.
 * A function interval is treated as a poll without calling it, even when that function
 * would now return false. Calling it here would run the app's own function on every
 * cache notification. The observer copies `refetchInterval` onto `query.options` at
 * runtime; the query type does not declare it, and the last observer wins.
 */
export function countsTowardWarmupPause(query: {
  meta?: unknown;
  state?: { data?: unknown; status?: string };
  options?: object;
}): boolean {
  if (isNavWarmupMeta(query.meta)) return false;
  if (isBackgroundPoll(query) && hasSettled(query)) return false;
  return true;
}

function hasSettled(query: { state?: { data?: unknown; status?: string } }): boolean {
  const state = query.state;
  if (!state) return false;
  if (state.data !== undefined) return true;
  return state.status === 'error';
}

function refetchIntervalOf(options: object | undefined): number | false | IntervalFn | undefined {
  if (!options || !('refetchInterval' in options)) return undefined;
  return (options as { refetchInterval?: number | false | IntervalFn }).refetchInterval;
}

function isBackgroundPoll(query: { options?: object }): boolean {
  const interval = refetchIntervalOf(query.options);
  if (typeof interval === 'number') return interval > 0;
  return typeof interval === 'function';
}

function hrefPath(href: string): string {
  const q = href.indexOf('?');
  return q >= 0 ? href.slice(0, q) : href;
}

function useNavRoutePrefetch(role: string | null | undefined, enabled: boolean) {
  const router = useRouter();
  useEffect(() => {
    if (!enabled) return;
    const paths = new Set<string>();
    for (const g of railNavGroups(role)) {
      paths.add(hrefPath(g.href ?? g.items[0]?.href ?? '/brief'));
      for (const item of g.items) paths.add(hrefPath(item.href));
    }
    for (const path of paths) {
      try {
        router.prefetch(path);
      } catch {
        /* best-effort route code warm-up */
      }
    }
  }, [enabled, role, router]);
}

/** Low-priority background prefetch of other capability domains after the active page settles. */
export function useNavQueryWarmup() {
  const pathname = usePathname() || '/';
  const searchParams = useSearchParams();
  const searchStr = searchParams.toString();
  const qc = useQueryClient();
  const { data: me, isError: meError } = useCurrentUser();
  const authenticated = Boolean(me && !meError);
  const role = me?.role ? String(me.role) : null;

  const activeDomainId = activeNavGroup(pathname, searchStr ? `?${searchStr}` : '')?.id ?? null;

  const activeFetchingCount = useIsFetching({
    predicate: (q: Query) => countsTowardWarmupPause(q),
  });

  const schedulerRef = useRef<NavWarmupScheduler | null>(null);
  if (!schedulerRef.current) {
    schedulerRef.current = new NavWarmupScheduler({
      concurrency: 2,
      prefetch: async (item) => {
        await prefetchNavWarmupQuery(qc, item.query);
      },
      onEvent: publishWarmupEvent,
    });
  }
  const scheduler = schedulerRef.current;

  const domains = useMemo(
    () => (authenticated ? navWarmupDomainsForRole(role, me, myAccountsChoice()) : []),
    [authenticated, role, me],
  );

  const loggedOutOrLogin = !authenticated || pathname.startsWith('/login');

  useEffect(() => {
    if (loggedOutOrLogin) {
      scheduler.pause('signed-out');
      return;
    }
    scheduler.pause('route');
    scheduler.setQueue(flattenDomainQueue(domains, activeDomainId));
  }, [loggedOutOrLogin, pathname, activeDomainId, domains, scheduler]);

  useEffect(() => {
    if (loggedOutOrLogin) return;
    if (activeFetchingCount > 0) {
      const reason = warmupCaptureOn() ? `page-read ${activeFetchingCount} ${pauseHeads(qc)}` : 'page-read';
      if (!scheduler.pausedState) scheduler.pause(reason);
      else publishWarmupEvent('pause', reason);
      return;
    }
    const cancel = scheduleAfterIdle(() => {
      const reason = warmupCaptureOn() ? `settled, polls still fetching ${settledPollCount(qc)}` : 'idle';
      scheduler.setQueue(flattenDomainQueue(domains, activeDomainId));
      scheduler.unpause(reason);
      scheduler.tryPump();
    });
    return cancel;
  }, [activeFetchingCount, loggedOutOrLogin, pathname, activeDomainId, domains, scheduler, qc]);

  useNavRoutePrefetch(role, !loggedOutOrLogin);
}

function warmupCaptureOn(): boolean {
  return Boolean((globalThis as { __cipNavWarmupCapture?: boolean }).__cipNavWarmupCapture);
}

function settledPollCount(qc: ReturnType<typeof useQueryClient>): number {
  return qc
    .getQueryCache()
    .findAll({ fetchStatus: 'fetching' })
    .filter((query) => !isNavWarmupMeta(query.meta) && !countsTowardWarmupPause(query)).length;
}

/** First segment of each fetching query that is holding the warm-up. No ids or filters. */
function pauseHeads(qc: ReturnType<typeof useQueryClient>): string {
  const heads = qc
    .getQueryCache()
    .findAll({ fetchStatus: 'fetching' })
    .filter((query) => countsTowardWarmupPause(query))
    .map((query) => (typeof query.queryKey[0] === 'string' ? query.queryKey[0] : 'query'))
    .slice(0, 4);
  return heads.join('+') || 'none';
}

export type NavWarmupLogEntry = { event: 'pause' | 'start' | 'complete'; reason: string; at: number };

/**
 * Scheduler trace for measurement. Off unless the page set `__cipNavWarmupCapture`.
 * A pause reason may name the first segment of a query key, never its ids or filters.
 * An identical reason is not stored twice. A burst of different counts can still fill
 * the buffer; start and complete are not reserved.
 */
export function publishWarmupEvent(event: NavWarmupLogEntry['event'], reason: string): void {
  const host = globalThis as { __cipNavWarmupCapture?: boolean; __cipNavWarmup?: NavWarmupLogEntry[]; __cipNavWarmupLastPause?: string };
  if (!host.__cipNavWarmupCapture) return;
  if (event === 'pause' && host.__cipNavWarmupLastPause === reason) return;
  host.__cipNavWarmupLastPause = event === 'pause' ? reason : '';
  const entry: NavWarmupLogEntry = { event, reason, at: Date.now() };
  const log = host.__cipNavWarmup ?? [];
  log.push(entry);
  if (log.length > 40) log.splice(0, log.length - 40);
  host.__cipNavWarmup = log;
}

/** @internal test helper — ensures registry entries are GET-shaped only. */
export function isReadWarmupQuery(def: NavWarmupQueryDef): boolean {
  return typeof def.queryFn === 'function' && Array.isArray(def.queryKey);
}