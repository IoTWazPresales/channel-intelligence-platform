import { QueryClient, QueryObserver } from '@tanstack/react-query';

import { administrationOverviewQueryOptions } from '@/features/administration/adminQueryOptions';
import { dashboardListQueryOptions } from '@/features/dashboards/dashboardList';
import { stewardshipSummaryQueryOptions } from '@/features/data-stewardship/stewardshipQueryOptions';
import { listingCaptureMetaQueryOptions } from '@/features/market-listings/listingMetaQueryOptions';
import { planningOverviewQueryOptions } from '@/features/planning/planningQueryOptions';
import {
  cporFundingChromeQueryOptions,
  cporSettlementBookQueryOptions,
} from '@/features/promotions-funding/cporQueryOptions';
import { briefSignalsQueryOptions } from '@/features/shell/useBriefSignals';
import { filterNavGroupsForRole, isCommercialPlannerEnabled, navGroups } from '@/features/shell/navConfig';
import {
  COVER_DISTRIBUTION_STALE_MS,
  coverDistributionQueryKey,
  fetchCoverDistribution,
} from '@/features/stock/coverQueryOptions';
import { supplyOverviewQueryOptions } from '@/features/supply-inbound/supplyQueryOptions';
import type { CurrentUser } from '@/features/shell/useCurrentUser';
import { myAccountsChoice, type MyAccountsChoice } from '@/lib/myAccounts';

/** Attached to every warm-up prefetch so active-page fetches stay distinguishable. */
export const NAV_WARMUP_META = { navWarmup: true } as const;

export type NavWarmupQueryDef = {
  queryKey: readonly unknown[];
  queryFn: (ctx: { signal: AbortSignal }) => Promise<unknown>;
  staleTime?: number;
};

export type NavWarmupDomain = {
  id: string;
  route: string;
  queries: NavWarmupQueryDef[];
};

function groupsForRole(role: string | null | undefined): typeof navGroups {
  let groups = navGroups;
  if (!isCommercialPlannerEnabled()) {
    groups = navGroups
      .filter((g) => g.id !== 'funding')
      .map((g) => ({
        ...g,
        items: g.items.filter(
          (i) => !i.href.startsWith('/commercial-planner') && i.href !== '/promotions',
        ),
      }))
      .filter((g) => g.items.length > 0);
  }
  return filterNavGroupsForRole(groups, role);
}

function domainQueries(id: string, me: CurrentUser | undefined, accountsChoice: MyAccountsChoice): NavWarmupQueryDef[] {
  switch (id) {
    case 'overview':
      return [
        briefSignalsQueryOptions(accountsChoice),
        dashboardListQueryOptions(me),
      ];
    case 'stock':
      return [
        {
          queryKey: coverDistributionQueryKey,
          queryFn: ({ signal }) => fetchCoverDistribution(signal),
          staleTime: COVER_DISTRIBUTION_STALE_MS,
        },
      ];
    case 'supply':
      return [supplyOverviewQueryOptions()];
    case 'planning':
      return [planningOverviewQueryOptions()];
    case 'funding':
      return [cporFundingChromeQueryOptions(), cporSettlementBookQueryOptions()];
    case 'market':
      return [listingCaptureMetaQueryOptions()];
    case 'data':
      return [stewardshipSummaryQueryOptions()];
    case 'admin':
      return [administrationOverviewQueryOptions()];
    default:
      return [];
  }
}

/** Domains the signed-in role may see, each with read-only warm-up queries (heavy reads omitted). */
export function navWarmupDomainsForRole(
  role: string | null | undefined,
  me: CurrentUser | undefined,
  accountsChoice: MyAccountsChoice = myAccountsChoice(),
): NavWarmupDomain[] {
  const visible = new Set(groupsForRole(role).map((g) => g.id));
  const out: NavWarmupDomain[] = [];
  for (const g of navGroups) {
    if (!visible.has(g.id)) continue;
    const queries = domainQueries(g.id, me, accountsChoice);
    if (queries.length === 0) continue;
    const route = (g.href ?? g.items[0]?.href ?? '/brief').split('?')[0];
    out.push({ id: g.id, route, queries });
  }
  return out;
}

/**
 * Prefetch one warm-up read and hold an observer until it settles.
 * The page uses the same cache key. TanStack Query aborts an in-flight fetch
 * when the last observer leaves if the query function read `signal`, and it
 * discards the result. Opening /supply mounts that observer and then drops it
 * while the route settles, so the overview was requested again. This observer
 * is not the page, so the in-flight read finishes and the page reuses it.
 */
export async function prefetchNavWarmupQuery(
  qc: QueryClient,
  def: NavWarmupQueryDef,
): Promise<void> {
  const observer = new QueryObserver(qc, {
    queryKey: def.queryKey,
    queryFn: def.queryFn,
    staleTime: def.staleTime,
    meta: NAV_WARMUP_META,
  });
  const unsubscribe = observer.subscribe(() => undefined);
  try {
    await qc.prefetchQuery({
      ...def,
      meta: NAV_WARMUP_META,
    });
  } finally {
    unsubscribe();
  }
}