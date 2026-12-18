'use client';

import { Box, Typography } from '@mui/material';
import { useQuery } from '@tanstack/react-query';
import type { ColDef, ICellRendererParams } from 'ag-grid-community';
import { useMemo } from 'react';

import { EnterpriseDataGrid } from '@/components/EnterpriseDataGrid';
import { ModuleDataSection } from '@/components/ModuleDataSection';
import { apiGet } from '@/lib/api';

import { formatMatrixCell, type MatrixCell } from './competitionMatrix';

type MatrixProduct = { id: number; sku?: string | null; name?: string | null };
type MatrixPayload = {
  data_unavailable?: boolean;
  products: MatrixProduct[];
  retailers: string[];
  cells: MatrixCell[];
};

type MatrixRow = { product: MatrixProduct; cells: Record<string, MatrixCell | undefined> };

function productLabel(product: MatrixProduct): string {
  return product.sku || product.name || `Product ${product.id}`;
}

export function CompetitionMatrixLens() {
  const matrix = useQuery({
    queryKey: ['competition-matrix'],
    queryFn: ({ signal }) => apiGet<MatrixPayload>('/api/v1/competition/matrix', { signal }),
  });
  const rows = useMemo<MatrixRow[]>(() => {
    const byProduct = new Map<number, Record<string, MatrixCell | undefined>>();
    for (const cell of matrix.data?.cells ?? []) {
      const entry = byProduct.get(cell.product_id) ?? {};
      entry[cell.host] = cell;
      byProduct.set(cell.product_id, entry);
    }
    return (matrix.data?.products ?? []).map((product) => ({
      product,
      cells: byProduct.get(product.id) ?? {},
    }));
  }, [matrix.data]);
  const columnDefs = useMemo<ColDef<MatrixRow>[]>(() => {
    const retailers = matrix.data?.retailers ?? [];
    return [
      {
        colId: 'product',
        headerName: 'Product',
        pinned: 'left',
        minWidth: 180,
        flex: 1,
        valueGetter: (p) => (p.data ? productLabel(p.data.product) : ''),
      },
      ...retailers.map((host) => ({
        colId: host,
        headerName: host,
        minWidth: 220,
        flex: 1,
        autoHeight: true,
        wrapText: true,
        valueGetter: (p: { data?: MatrixRow }) => formatMatrixCell(p.data?.cells[host]),
        cellRenderer: (p: ICellRendererParams<MatrixRow>) => (
          <Typography variant="body2" sx={{ whiteSpace: 'pre-line', py: 0.5 }} data-testid={`competition-matrix-cell-${p.data?.product.id}-${host}`}>
            {formatMatrixCell(p.data?.cells[host])}
          </Typography>
        ),
      })),
    ];
  }, [matrix.data?.retailers]);
  const unavailable = matrix.isError || Boolean(matrix.data?.data_unavailable);

  return (
    <Box sx={{ mt: 2 }} data-testid="competition-matrix">
      <ModuleDataSection
        isLoading={matrix.isLoading}
        isError={unavailable}
        error={unavailable ? new Error('The competition matrix could not be loaded') : null}
        onRetry={() => void matrix.refetch()}
        isEmpty={!unavailable && !matrix.isLoading && rows.length === 0}
        empty={{
          title: 'No matched competitor prices yet',
          description: 'Approved and auto matches appear here, with our shelf price and their stored price for each retailer.',
        }}
        loadingLabel="Loading the competition matrix…"
      >
        <EnterpriseDataGrid<MatrixRow>
          rowData={rows}
          columnDefs={columnDefs}
          height={420}
          gridOptions={{ getRowId: (p) => String(p.data.product.id) }}
        />
      </ModuleDataSection>
    </Box>
  );
}
