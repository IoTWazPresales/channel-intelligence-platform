'use client';

import { Alert, Button, Paper, Stack, Typography } from '@mui/material';
import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';

import { DistributorTermsDialog } from '@/features/commercial-planner/CommercialTermsDialogs';
import { apiGet } from '@/lib/api';

export type DistributorTermRow = {
  id: number;
  distributor_id: number;
  distributor_code: string;
  distributor_name: string;
  distributor_margin_pct: number;
};

type Props = {
  distributorId: number;
  distributorCode: string;
  distributorName?: string;
};

export function DistributorCommercialTermsPanel({ distributorId, distributorCode, distributorName }: Props) {
  const { data, isLoading, isError, error } = useQuery({
    queryKey: ['commercial-planner', 'distributor-terms', 'by-distributor', distributorId],
    queryFn: ({ signal }) =>
      apiGet<DistributorTermRow[]>(`/api/v1/commercial-planner/distributor-terms?distributor_id=${distributorId}`, {
        signal,
      }),
    enabled: distributorId > 0,
  });

  const term = data?.length === 1 ? data[0] : undefined;
  const [dlgOpen, setDlgOpen] = useState(false);

  return (
    <Paper variant="outlined" sx={{ p: 1.25, mb: 1.25 }} data-testid="distributor-commercial-terms-panel">
      <Typography variant="subtitle2" sx={{ mb: 0.75 }}>
        Commercial terms
      </Typography>
      <Typography variant="caption" color="text.secondary" display="block" sx={{ mb: 1 }}>
        This default feeds Plans & line economics. Plan-line overrides may still be applied later. Configure on
        this page or bulk edit in Plans & line economics → Planner defaults.
      </Typography>
      {isLoading ? (
        <Typography variant="body2" color="text.secondary">
          Loading commercial terms…
        </Typography>
      ) : isError ? (
        <Alert severity="error">{String((error as Error)?.message ?? 'Failed to load terms')}</Alert>
      ) : !term ? (
        <Stack spacing={1}>
          <Typography variant="body2" color="text.secondary" data-testid="distributor-terms-empty">
            No commercial terms configured for this distributor.
          </Typography>
          <Button size="small" variant="outlined" onClick={() => setDlgOpen(true)} data-testid="distributor-terms-create">
            Create commercial terms
          </Button>
        </Stack>
      ) : (
        <Stack spacing={1}>
          <Typography variant="body2">
            <strong>Distributor margin %:</strong> {(term.distributor_margin_pct * 100).toFixed(2)}%
          </Typography>
          <Button size="small" variant="outlined" onClick={() => setDlgOpen(true)} data-testid="distributor-terms-edit">
            Edit commercial terms
          </Button>
        </Stack>
      )}

      {dlgOpen ? (
        <DistributorTermsDialog
          target={{
            distributorId,
            distributorName: term?.distributor_name ?? distributorName ?? distributorCode,
            termId: term?.id ?? null,
            margin: term?.distributor_margin_pct,
          }}
          onClose={() => setDlgOpen(false)}
        />
      ) : null}
    </Paper>
  );
}
