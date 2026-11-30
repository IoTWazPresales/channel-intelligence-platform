import { apiGet } from '@/lib/api';

import type { SupplyOverview } from './types';

export const supplyOverviewQueryKey = ['supply', 'overview'] as const;

/**
 * Shared by SupplyChrome and background nav warm-up (same cache key).
 * The warm-up prefetch holds an observer until this read settles, so leaving
 * the route does not abort it and make the page ask again.
 */
export function supplyOverviewQueryOptions() {
  return {
    queryKey: supplyOverviewQueryKey,
    queryFn: ({ signal }: { signal: AbortSignal }) =>
      apiGet<SupplyOverview>('/api/v1/supply/overview', { signal }),
    staleTime: 30_000,
  };
}