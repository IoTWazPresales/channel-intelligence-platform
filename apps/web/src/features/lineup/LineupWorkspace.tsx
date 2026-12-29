'use client';

import { Box } from '@mui/material';
import { useQuery } from '@tanstack/react-query';
import { useSearchParams } from 'next/navigation';

import { LineupGroupsPanel } from '@/features/lineup/LineupGroupsPanel';
import { LineupPlanActionBar } from '@/features/lineup/LineupPlanActionBar';
import { type LineupPlanRow } from '@/features/lineup/lineupTypes';
import {
  filterLineupRowsBySlice,
  parseExactLineupProductId,
  parseLineupApprovalFilter,
  parseLineupSlice,
} from '@/features/lineup/lineupViews';
import { ModuleDataSection } from '@/components/ModuleDataSection';
import { apiGet } from '@/lib/api';
import { toQueryError } from '@/lib/queryError';

export function LineupWorkspace() {
  const searchParams = useSearchParams();
  const slice = parseLineupSlice(searchParams?.get('customer'), searchParams?.get('period'));
  const pendingOnly = parseLineupApprovalFilter(searchParams?.get('approval')) === 'pending';
  const productId = parseExactLineupProductId(searchParams?.get('product'));

  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: ['lineup-items'],
    queryFn: ({ signal }) => apiGet<LineupPlanRow[]>('/api/v1/lineup/items', { signal }),
  });

  const rows = data ?? [];
  const sliced = filterLineupRowsBySlice(rows, slice);
  const scopeKey = `${slice?.customerId ?? ''}|${slice?.periodStart ?? ''}|${productId ?? ''}|${pendingOnly}`;

  return (
    <Box data-testid="lineup-workspace" sx={{ display: 'flex', flexDirection: 'column' }}>
      <ModuleDataSection
        isLoading={isLoading}
        isError={isError}
        error={toQueryError(error)}
        onRetry={() => void refetch()}
        isEmpty={rows.length === 0}
        empty={{
          title: 'No line-up plan rows',
          description: 'Use Calc and Apply on the net requirement bar when forecast pairs exist, or ingest via Steward.',
          primary: { label: 'Steward imports', href: '/admin/imports' },
        }}
      >
        <LineupGroupsPanel
          key={scopeKey}
          rows={sliced}
          slice={slice}
          pendingOnly={pendingOnly}
          productId={productId}
        />
      </ModuleDataSection>
      <LineupPlanActionBar slice={slice} newestShown={sliced.map((r) => r.period_start).sort().at(-1)} />
    </Box>
  );
}
