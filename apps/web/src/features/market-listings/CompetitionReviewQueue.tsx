'use client';

import { Box, Button, Checkbox, Stack, Typography } from '@mui/material';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';

import { ModuleDataSection } from '@/components/ModuleDataSection';
import { useCurrentUser } from '@/features/shell/useCurrentUser';
import { Panel } from '@/features/workbench-ui/Panel';
import { apiGet, apiPost } from '@/lib/api';

type ReviewRow = {
  id: string;
  sku?: string | null;
  name?: string | null;
  url?: string | null;
  price?: string | number | null;
  currency?: string | null;
  on_promo?: boolean | null;
  score?: number | null;
  observed_at?: string | null;
};

type ReviewPayload = {
  preview_id: string | null;
  status?: string | null;
  review: ReviewRow[];
};

function canConfirm(role: string | undefined): boolean {
  return role === 'steward' || role === 'admin';
}

export function CompetitionReviewQueue() {
  const qc = useQueryClient();
  const { data: user } = useCurrentUser();
  const allowed = canConfirm(user?.role);
  const [picked, setPicked] = useState<string[]>([]);
  const review = useQuery({
    queryKey: ['competition-review'],
    queryFn: ({ signal }) => apiGet<ReviewPayload>('/api/v1/listing-capture/competition/current', { signal }),
  });
  const confirm = useMutation({
    mutationFn: (ids: string[]) =>
      apiPost(`/api/v1/listing-capture/competition/previews/${review.data?.preview_id}/confirm`, { ids }),
    onSuccess: async () => {
      setPicked([]);
      await qc.invalidateQueries({ queryKey: ['competition-review'] });
      await qc.invalidateQueries({ queryKey: ['competition-mappings'] });
      await qc.invalidateQueries({ queryKey: ['competition-matrix'] });
    },
  });
  const rows = review.data?.review ?? [];

  function toggle(id: string) {
    setPicked((current) => (current.includes(id) ? current.filter((item) => item !== id) : [...current, id]));
  }

  return (
    <Panel title="Review queue" subtitle="Matches between review and auto. Confirm stores them. Nothing is written before that.">
      <Box data-testid="competition-review">
        <ModuleDataSection
          isLoading={review.isLoading}
          isError={review.isError}
          error={review.isError ? new Error('The review queue could not be loaded') : null}
          onRetry={() => void review.refetch()}
          isEmpty={!review.isLoading && rows.length === 0}
          empty={{
            title: 'Nothing waiting for review',
            description: 'Propose candidates sends a score between the review and auto thresholds here.',
          }}
          loadingLabel="Loading the review queue…"
        >
          <Stack spacing={1}>
            {confirm.isError ? (
              <Typography variant="body2" color="error">
                The selected matches were not stored. Try again.
              </Typography>
            ) : null}
            {allowed ? (
              <Box>
                <Button
                  size="small"
                  variant="contained"
                  disabled={picked.length === 0 || confirm.isPending || !review.data?.preview_id}
                  onClick={() => confirm.mutate(picked)}
                  data-testid="competition-review-confirm-selected"
                >
                  Confirm selected
                </Button>
              </Box>
            ) : null}
            {rows.map((row) => (
              <Stack key={row.id} direction="row" spacing={1} alignItems="center" data-testid="competition-review-row">
                {allowed ? (
                  <Checkbox
                    size="small"
                    checked={picked.includes(row.id)}
                    onChange={() => toggle(row.id)}
                    inputProps={{ 'aria-label': `Select ${row.sku || row.name || row.id}` }}
                  />
                ) : null}
                <Box sx={{ flex: 1, minWidth: 0 }}>
                  <Typography variant="body2" noWrap>
                    {row.sku || 'Our product'} · {row.name || row.url}
                  </Typography>
                  <Typography variant="caption" color="text.secondary" noWrap>
                    {[row.price, row.currency, row.on_promo ? 'promo' : '', row.observed_at?.slice(0, 10)]
                      .filter(Boolean)
                      .join(' · ') || 'No price on this row'}
                    {row.score != null ? ` · score ${row.score}` : ''}
                  </Typography>
                </Box>
                {allowed ? (
                  <Button
                    size="small"
                    variant="outlined"
                    disabled={confirm.isPending || !review.data?.preview_id}
                    onClick={() => confirm.mutate([row.id])}
                  >
                    Confirm
                  </Button>
                ) : null}
              </Stack>
            ))}
          </Stack>
        </ModuleDataSection>
      </Box>
    </Panel>
  );
}
