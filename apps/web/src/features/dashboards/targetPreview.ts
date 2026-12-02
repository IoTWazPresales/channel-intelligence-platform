'use client';

import { useQuery } from '@tanstack/react-query';
import { useMemo } from 'react';

import { executeV2 } from './builder/api';
import type { CatalogV2, DefinitionV2, V2Measure, V2Request, V2Response } from './builder/types';
import { actualToDateWindow, ownedComparison } from './builder/dates';
import type { DateWindow } from './builder/types';
import { requestFor, sparklineGrain, sparklineRequest, withWindow, type RequestPlan } from './builder/requestFor';

export function refusalText(resp: V2Response | undefined): string | null {
  if (!resp || resp.ok) return null;
  const reasons = [...new Set((resp.refusals ?? []).map((item) => item.reason).filter(Boolean))];
  return reasons.length ? reasons.join(' ') : 'This figure is refused.';
}

export function measureTotal(resp: V2Response | undefined, measureId: string): number | null {
  if (!resp?.ok) return null;
  const total = resp.totals?.[measureId];
  const n = typeof total === 'number' ? total : total == null || total === '' ? null : Number(total);
  if (n == null || !Number.isFinite(n)) return null;
  // A zero with no rows is an empty actual, the same rule as the dashboard tile.
  if (n === 0 && resp.rows.length === 0) return null;
  return n;
}

/** The tile's own query against the existing v2 facts. Account scope rides on the request header. */
export function useTargetFacts(
  definition: DefinitionV2 | null,
  catalog: CatalogV2 | null | undefined,
  measure: V2Measure | undefined,
  accountsKey: string,
  asOf: string | null | undefined,
) {
  const plan = useMemo<RequestPlan | null>(() => {
    if (!definition || !catalog) return null;
    return requestFor(definition, { catalog, filters: {}, window: null });
  }, [definition, catalog]);
  const request: V2Request | null = plan?.status === 'ready' ? plan.request : null;
  const mode = definition?.display?.kpi?.mode;
  const fullWindow: DateWindow = plan?.status === 'ready' ? plan.window : null;
  const bounded = asOf === undefined ? null : actualToDateWindow(fullWindow, asOf);
  const actualRequest = request && bounded ? withWindow(request, bounded) : null;
  const comparison = plan?.status === 'ready' ? ownedComparison(plan.window, mode) : { owned: false as const, window: null };
  const compareRequest = request && comparison.owned && comparison.window ? withWindow(request, comparison.window) : null;
  const grain = plan?.status === 'ready' ? sparklineGrain(measure, plan) : false;
  const sparkRequest = actualRequest && grain !== false ? sparklineRequest(actualRequest, grain) : null;

  const actualQ = useQuery({
    queryKey: ['target-preview', 'actual', actualRequest, accountsKey],
    enabled: Boolean(actualRequest),
    placeholderData: () => undefined,
    queryFn: ({ signal }) => executeV2(actualRequest as V2Request, signal),
  });
  const compareQ = useQuery({
    queryKey: ['target-preview', 'compare', compareRequest, accountsKey],
    enabled: Boolean(compareRequest),
    placeholderData: () => undefined,
    queryFn: ({ signal }) => executeV2(compareRequest as V2Request, signal),
  });
  const sparkQ = useQuery({
    queryKey: ['target-preview', 'spark', sparkRequest, accountsKey],
    enabled: Boolean(sparkRequest),
    placeholderData: () => undefined,
    queryFn: ({ signal }) => executeV2(sparkRequest as V2Request, signal),
  });
  return { plan, actualQ, compareQ, sparkQ, comparison };
}
