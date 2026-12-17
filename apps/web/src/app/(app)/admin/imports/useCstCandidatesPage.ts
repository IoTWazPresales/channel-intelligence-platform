'use client';

import { useQuery } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useState } from 'react';

import { apiGet } from '@/lib/api';
import {
  STEWARD_CANDIDATE_PAGE_SIZE_OPTIONS,
  type StewardCandidatePageSize,
} from '@/features/import-steward/stewardCandidatesQuery';

import {
  CST_IMPORT_STEWARD_CONFIG,
  type CstCandidatesPageResponse,
  type CstEntityTabId,
} from './cstImportSteward.config';

export { STEWARD_CANDIDATE_PAGE_SIZE_OPTIONS };

/** `entity` then `status` in `candidatesPageQueryKey` (search is appended by the hook). */
const CST_CANDIDATES_ENTITY_KEY_INDEX = 3;
const CST_CANDIDATES_STATUS_KEY_INDEX = 4;

function keepCstCandidatesIfSameList<T>(
  previousData: T | undefined,
  previousQuery: { queryKey: readonly unknown[] } | undefined,
  entity: string,
  status: string,
): T | undefined {
  if (!previousData || !previousQuery) return undefined;
  const key = previousQuery.queryKey;
  if (key[CST_CANDIDATES_ENTITY_KEY_INDEX] !== entity) return undefined;
  if (key[CST_CANDIDATES_STATUS_KEY_INDEX] !== status) return undefined;
  return previousData;
}

export function useCstCandidatesPage(
  importJobId: number,
  entity: CstEntityTabId,
  status: string,
  options?: { enabled?: boolean; search?: string }
) {
  const search = options?.search ?? '';
  const queryEnabled = options?.enabled !== false && importJobId > 0;
  const [page, setPage] = useState(0);
  const [pageSize, setPageSize] = useState<StewardCandidatePageSize>(100);
  const skip = page * pageSize;

  useEffect(() => {
    setPage(0);
  }, [entity, status, search]);

  const queryKey = useMemo(
    () => [...CST_IMPORT_STEWARD_CONFIG.candidatesPageQueryKey(importJobId, entity, status, skip, pageSize), search],
    [importJobId, entity, status, skip, pageSize, search]
  );

  const query = useQuery({
    queryKey,
    enabled: queryEnabled,
    refetchOnWindowFocus: false,
    // A new search changes the query key. Without the previous page, the list
    // drops to a skeleton until the next response, and the row the operator
    // just filtered for unmounts. Keep the page when the entity and status
    // are unchanged (a tab or queue change must not show the other list).
    placeholderData: (previousData, previousQuery) =>
      keepCstCandidatesIfSameList(previousData, previousQuery, entity, status),
    queryFn: ({ signal }) => {
      const params = new URLSearchParams({
        skip: String(skip),
        limit: String(pageSize),
        entity,
        status,
      });
      if (search) params.set('search', search);
      return apiGet<CstCandidatesPageResponse>(
        `/api/v1/imports/jobs/${importJobId}/cst-candidates?${params}`,
        { signal }
      );
    },
  });

  const total = query.data?.total ?? 0;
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
    query,
    candidates: query.data?.items ?? [],
    total,
    page,
    setPage,
    pageSize,
    setPageSize: setPageSizeAndReset,
    pageCount,
    skip,
  };
}
