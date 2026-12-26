'use client';

import { Alert, Button, MenuItem, Stack, TextField, Typography } from '@mui/material';
import { useMutation, useQuery } from '@tanstack/react-query';
import { useSearchParams } from 'next/navigation';
import { useState } from 'react';

import { apiDownloadBlob, apiGet } from '@/lib/api';

type Quarter = { period_label: string; products: number; missing: number };

const GAPS = '/api/v1/commercial-planner/sku-assumptions/lineup-gaps';

/** Line-up products of one quarter without a SKU assumption, as a file for the upload below. */
export function SkuAssumptionGaps() {
  const asked = useSearchParams().get('quarter');
  const [chosen, setChosen] = useState<string | null>(null);
  const gaps = useQuery({
    queryKey: ['sku-assumption-gaps'],
    queryFn: ({ signal }) => apiGet<{ quarters: Quarter[] }>(GAPS, { signal }),
  });
  const download = useMutation({
    mutationFn: (period: string) =>
      apiDownloadBlob(`${GAPS}.csv?period_label=${encodeURIComponent(period)}`, `sku_assumptions_missing_${period}.csv`),
  });
  const quarters = gaps.data?.quarters ?? [];
  const wanted = chosen ?? asked;
  const quarter = quarters.find((q) => q.period_label === wanted) ?? (chosen || !asked ? quarters[0] : undefined);

  return (
    <Stack spacing={1} sx={{ mb: 3 }} data-testid="sku-gaps">
      <Typography variant="subtitle1" component="h2">
        Line-up products without a SKU assumption
      </Typography>
      {gaps.isError ? (
        <Alert severity="error" action={<Button size="small" color="inherit" onClick={() => void gaps.refetch()}>Retry</Button>}>
          The line-up quarters could not be loaded.
        </Alert>
      ) : gaps.isLoading ? (
        <Typography variant="body2" color="text.secondary">Loading…</Typography>
      ) : quarters.length === 0 ? (
        <Typography variant="body2" color="text.secondary">No line-up is loaded yet.</Typography>
      ) : (
        <>
          <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1} alignItems={{ xs: 'stretch', sm: 'center' }}>
            <TextField
              select
              size="small"
              label="Quarter"
              value={quarter?.period_label ?? ''}
              onChange={(e) => setChosen(e.target.value)}
              sx={{ minWidth: 140 }}
            >
              {quarters.map((q) => (
                <MenuItem key={q.period_label} value={q.period_label}>
                  {q.period_label}
                </MenuItem>
              ))}
            </TextField>
            <Button
              size="small"
              variant="contained"
              disabled={!quarter?.missing || download.isPending}
              onClick={() => quarter && download.mutate(quarter.period_label)}
              data-testid="sku-gaps-download"
            >
              Download products to fill in
            </Button>
          </Stack>
          <Typography variant="body2" color="text.secondary" data-testid="sku-gaps-count">
            {quarter
              ? quarter.missing
                ? `${quarter.missing} of ${quarter.products} line-up products for ${quarter.period_label} have no SKU assumption.`
                : `All ${quarter.products} line-up products for ${quarter.period_label} have a SKU assumption.`
              : `No line-up for ${asked}. Choose another quarter.`}
          </Typography>
          <Typography variant="caption" color="text.secondary">
            Product codes, VAT and the latest stored exchange rate are filled in. Add PM cost
            (<code>controlled_cost_amount</code>), the total reserve (<code>reserve_total_pct</code>) and the share of it for
            promotions (<code>campaign_support_reserve_split_pct</code>), then upload the same file below. Rows you leave empty
            are not saved.
          </Typography>
        </>
      )}
      {download.isError ? <Alert severity="error">The download failed. Try again.</Alert> : null}
    </Stack>
  );
}
