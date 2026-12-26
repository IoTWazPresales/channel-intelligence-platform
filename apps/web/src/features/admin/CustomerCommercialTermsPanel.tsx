'use client';

import { Alert, Button, Link as MuiLink, Paper, Stack, Typography } from '@mui/material';
import { useQuery } from '@tanstack/react-query';
import NextLink from 'next/link';
import { useState } from 'react';

import { CustomerTermsDialog } from '@/features/commercial-planner/CommercialTermsDialogs';
import { apiGet } from '@/lib/api';

export type CustomerTermRow = {
  id: number;
  customer_id: number;
  customer_code: string;
  customer_name: string;
  customer_margin_pct: number;
  customer_rebate_pct: number;
  target_cover_weeks?: number | null;
};

type Props = {
  customerId: number;
  customerCode: string;
  customerName?: string;
};

export function CustomerCommercialTermsPanel({ customerId, customerCode, customerName }: Props) {
  const { data, isLoading, isError, error } = useQuery({
    queryKey: ['commercial-planner', 'customer-terms', 'by-customer', customerId],
    queryFn: ({ signal }) =>
      apiGet<CustomerTermRow[]>(`/api/v1/commercial-planner/customer-terms?customer_id=${customerId}`, { signal }),
    enabled: customerId > 0,
  });

  const term = data?.length === 1 ? data[0] : undefined;

  const [dlgOpen, setDlgOpen] = useState(false);

  return (
    <Paper variant="outlined" sx={{ p: 1.25, mb: 1.5 }} data-testid="customer-commercial-terms-panel">
      <Typography variant="subtitle2" sx={{ mb: 0.75 }}>
        Commercial terms
      </Typography>
      <Typography variant="caption" color="text.secondary" display="block" sx={{ mb: 1 }}>
        These defaults feed plan-line economics and promotion cases. Plan-line overrides may still apply. Bulk steward grid:{' '}
        <MuiLink component={NextLink} href="/admin/customer-commercial-terms" underline="hover">
          Customer commercial terms
        </MuiLink>
        .
      </Typography>
      {isLoading ? (
        <Typography variant="body2" color="text.secondary">
          Loading commercial terms…
        </Typography>
      ) : isError ? (
        <Alert severity="error">{String((error as Error)?.message ?? 'Failed to load terms')}</Alert>
      ) : !term ? (
        <Stack spacing={1}>
          <Typography variant="body2" color="text.secondary" data-testid="customer-terms-empty">
            No commercial terms configured for this customer.
          </Typography>
          <Button size="small" variant="outlined" onClick={() => setDlgOpen(true)} data-testid="customer-terms-create">
            Create commercial terms
          </Button>
        </Stack>
      ) : (
        <Stack spacing={1}>
          <Typography variant="body2">
            <strong>Customer margin %:</strong> {(term.customer_margin_pct * 100).toFixed(2)}%
          </Typography>
          <Typography variant="body2">
            <strong>Customer rebate / support %:</strong> {(term.customer_rebate_pct * 100).toFixed(2)}%
          </Typography>
          <Typography variant="body2">
            <strong>Target cover:</strong> {term.target_cover_weeks == null ? 'Not set' : `${term.target_cover_weeks} weeks`}
          </Typography>
          <Button size="small" variant="outlined" onClick={() => setDlgOpen(true)} data-testid="customer-terms-edit">
            Edit commercial terms
          </Button>
        </Stack>
      )}

      {dlgOpen ? (
        <CustomerTermsDialog
          target={{
            customerId,
            customerName: term?.customer_name ?? customerName ?? customerCode,
            termId: term?.id ?? null,
            margin: term?.customer_margin_pct,
            rebate: term?.customer_rebate_pct,
            coverWeeks: term?.target_cover_weeks,
          }}
          onClose={() => setDlgOpen(false)}
        />
      ) : null}
    </Paper>
  );
}
