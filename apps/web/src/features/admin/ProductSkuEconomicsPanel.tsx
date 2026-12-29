'use client';

import { Alert, Button, Link, Paper, Stack, Typography } from '@mui/material';
import { useQuery } from '@tanstack/react-query';
import NextLink from 'next/link';
import { useState } from 'react';

import { VALUES, type SkuValues } from '@/features/commercial-planner/quarterValues';
import { SkuValuesDialog } from '@/features/commercial-planner/SkuValuesDialog';
import { SkuValuesTable } from '@/features/commercial-planner/SkuValuesTable';
import { apiGet } from '@/lib/api';

/** One product's costs and reserves, per quarter. */
export function ProductSkuEconomicsPanel({ productId, productSku }: { productId: number; productSku: string }) {
  const [editing, setEditing] = useState<SkuValues | 'new' | null>(null);
  const { data, isLoading, isError, error } = useQuery({
    queryKey: ['sku-values', 'by-product', productId],
    queryFn: ({ signal }) => apiGet<SkuValues[]>(`${VALUES}?product_id=${productId}`, { signal }),
    enabled: productId > 0,
  });

  return (
    <Paper variant="outlined" sx={{ p: 1.25, mb: 1.5 }} data-testid="product-sku-economics-panel">
      <Stack direction="row" justifyContent="space-between" alignItems="center">
        <Typography variant="subtitle2">Costs and reserves</Typography>
        <Button size="small" onClick={() => setEditing('new')} data-testid="product-sku-economics-create">
          Add a quarter
        </Button>
      </Stack>
      <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>
        For a whole quarter, use one file on the <Link component={NextLink} href="/costs">Costs page</Link>.
      </Typography>
      {isLoading ? (
        <Typography variant="body2" color="text.secondary">Loading…</Typography>
      ) : isError ? (
        <Alert severity="error">{error instanceof Error ? error.message : 'The values could not be loaded.'}</Alert>
      ) : data?.length ? (
        <SkuValuesTable rows={data} onEdit={setEditing} />
      ) : (
        <Typography variant="body2" color="text.secondary" data-testid="product-sku-economics-empty">
          No costs or reserves are saved for this product.
        </Typography>
      )}
      {editing ? (
        <SkuValuesDialog
          product={{ id: productId, sku: productSku }}
          row={editing === 'new' ? undefined : editing}
          onClose={() => setEditing(null)}
        />
      ) : null}
    </Paper>
  );
}
