'use client';

import { useQuery } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useState } from 'react';

import { STEWARD_CANDIDATE_PAGE_SIZE_OPTIONS, type StewardCandidatePageSize } from '@/features/import-steward/stewardCandidatesQuery';

import { fetchCporHistoricalCandidates } from './cporHistoricalImportApi';
import type {
  CporCandidatesPageResponse,
  CporHistoricalCandidate,
  CporHistoricalSummary,
  CporEntityTabId,
  CporPlanClass,
} from './cporHistoricalSteward.config';
import { useCporImporter } from './cporImporter';

export { STEWARD_CANDIDATE_PAGE_SIZE_OPTIONS };

/** As the server searches a long list. ``needle`` is lower case. */
export const candidateHas = (c: CporHistoricalCandidate, needle: string) =>
  [c.token, ...(c.case_codes ?? []), ...(c.payment_customers ?? []), ...(c.suggestions ?? []).map((s) => s.label)]
    .some((v) => v.toLowerCase().includes(needle));

/**
 * Server-paginated candidates of a CPOR job for one entity tab (Unit C, S12).
 *
 * Simpler than {@link import('@/features/import-steward/useDsiCandidatesPage').useDsiCandidatesPage}:
 * the queue/plan_class chip filters server-side (S9 collision fix — no truncated-page client
 * slicing), so no DSI-style full-load escape hatch is needed here.
 */
export function useCporCandidatesPage(
  importJobId: number,
  entity: CporEntityTabId,
  planClass: CporPlanClass | null,
  options?: { enabled?: boolean; summary?: CporHistoricalSummary; summaryReadAt?: number; waiting?: boolean; search?: string }
) {
  const { id: importer, steward } = useCporImporter();
  const queryEnabled = options?.enabled !== false && importJobId > 0;
  const [page, setPage] = useState(0);
  const [pageSize, setPageSize] = useState<StewardCandidatePageSize>(100);
  const skip = page * pageSize;
  // Payment files can have thousands of case codes, so the search covers the whole tab.
  const search = importer === 'payments' ? options?.search?.trim().toLowerCase() ?? '' : '';

  useEffect(() => {
    setPage(0);
  }, [importJobId, entity, planClass, search]);

  const queryKey = useMemo(
    () => [
      ...steward.candidatesPageQueryKey(importJobId, entity, skip, pageSize, planClass, options?.summaryReadAt),
      ...(search ? [search] : []),
    ],
    [steward, importJobId, entity, skip, pageSize, planClass, options?.summaryReadAt, search]
  );

  // Only use complete, job-scoped data. Never filter a partial server page locally.
  const snapshot = options?.summary?.id === importJobId ? options.summary.candidate_snapshot?.[entity] : undefined;
  const local = useMemo(
    () => planClass || search
      ? snapshot?.filter((row) => (!planClass || row.plan_class === planClass) && (!search || candidateHas(row, search)))
      : snapshot,
    [snapshot, planClass, search]
  );
  const query = useQuery<CporCandidatesPageResponse>({
    queryKey,
    enabled: queryEnabled && !snapshot && !options?.waiting,
    staleTime: 60_000,
    refetchOnWindowFocus: false,
    placeholderData: (previousData, previousQuery) => {
      if (!previousData || !previousQuery) return undefined;
      const prevKey = previousQuery.queryKey as unknown as readonly unknown[];
      // Query key shape: [..., 'page', entity, skip, limit, planClass, listReadAt]. Keep placeholder only
      // when entity/planClass are unchanged — avoids a cross-tab / cross-queue data flash.
      if (prevKey[3] !== importJobId || prevKey[5] !== entity || prevKey[8] !== (planClass ?? 'all')) return undefined;
      return previousData;
    },
    queryFn: ({ signal }) =>
      fetchCporHistoricalCandidates(importJobId, entity, {
        skip, limit: pageSize, planClass, revision: options?.summary?.revision, search: search || undefined,
      }, signal, importer),
  });

  const total = local?.length ?? query.data?.total ?? 0;
  const pageItems = useMemo(() => local?.slice(skip, skip + pageSize), [local, skip, pageSize]);
  const pageCount = Math.max(1, Math.ceil(total / pageSize));

  useEffect(() => {
    if (query.isFetching) return;
    if (page > 0 && page >= pageCount) {
      setPage(Math.max(0, pageCount - 1));
    }
  }, [page, pageCount, query.isFetching]);

  const setPageSizeAndReset = useCallback((size: StewardCandidatePageSize) => {
    setPageSize(size);
    setPage(0);
  }, []);

  return {
    query: snapshot ? { ...query, isError: false, isLoading: false, isFetching: false } : query,
    /** The page is still the one of the list before. */
    isEarlierList: !snapshot && query.isPlaceholderData,
    candidates: pageItems ?? query.data?.items ?? [],
    total,
    page,
    setPage,
    pageSize,
    setPageSize: setPageSizeAndReset,
    pageCount,
    skip,
    counts: snapshot ? options?.summary?.unresolved_counts : query.data?.counts,
    planClassCounts: snapshot ? options?.summary?.plan_class_counts : query.data?.plan_class_counts,
  };
}
