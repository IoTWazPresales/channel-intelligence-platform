'use client';

import { Alert, Box, Button, Dialog, DialogActions, DialogContent, DialogTitle } from '@mui/material';
import type { ColDef, ICellRendererParams } from 'ag-grid-community';
import { useQuery } from '@tanstack/react-query';
import { useMemo, useState } from 'react';
import NextLink from 'next/link';

import { EnterpriseDataGrid } from '@/components/EnterpriseDataGrid';
import { ModuleDataSection } from '@/components/ModuleDataSection';
import { FundingChrome } from '@/features/promotions-funding/FundingChrome';
import { CustomerTermsDialog, type CustomerTermsTarget } from '@/features/commercial-planner/CommercialTermsDialogs';
import { EntitySearchAutocomplete } from '@/features/commercial-planner/EntitySearchAutocomplete';
import { TermProposalsPanel } from '@/features/commercial-planner/TermProposalsPanel';
import { FactColumnPicker, FactColumnsButton } from '@/features/workbench-ui/FactColumnPicker';
import { factGridLayout, useFactGridChrome } from '@/features/workbench-ui/gridFind';
import { ScopeBar } from '@/features/workbench-ui/controls';
import { useFactColumns } from '@/features/workbench-ui/useFactColumns';
import { apiGet } from '@/lib/api';

type CustomerTermRow = {
  id: number;
  customer_id: number;
  customer_code: string;
  customer_name: string;
  customer_margin_pct: number;
  customer_rebate_pct: number;
  target_cover_weeks?: number | null;
};

type CustomerPick = {
  id: number;
  customer_code: string;
  customer_name: string;
};

function pctLabel(v: number): string {
  return `${(Number(v) * 100).toFixed(2)}%`;
}

function CustomerTermsEditor() {
  const factColumns = useFactColumns<CustomerTermRow>('customer-terms');
  const gridChrome = useFactGridChrome('customer-terms', {
    findTestId: 'customer-terms-filter',
    label: 'Filter by code or name',
    layout: factGridLayout(factColumns),
  });
  const [target, setTarget] = useState<CustomerTermsTarget | null>(null);
  const [pickOpen, setPickOpen] = useState(false);

  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: ['commercial-planner', 'customer-terms', 'steward', gridChrome.query],
    queryFn: ({ signal }) => {
      const q = gridChrome.query.trim() ? `?q=${encodeURIComponent(gridChrome.query.trim())}` : '';
      return apiGet<CustomerTermRow[]>(`/api/v1/commercial-planner/customer-terms${q}`, { signal });
    },
  });

  const openAdd = () => setPickOpen(true);
  const openEdit = (row: CustomerTermRow) =>
    setTarget({
      customerId: row.customer_id,
      customerName: row.customer_name,
      termId: row.id,
      margin: row.customer_margin_pct,
      rebate: row.customer_rebate_pct,
      coverWeeks: row.target_cover_weeks,
    });

  const columnDefs = useMemo<ColDef<CustomerTermRow>[]>(
    () => [
      { field: 'customer_code', headerName: 'Customer code', flex: 1, minWidth: 120 },
      { field: 'customer_name', headerName: 'Customer name', flex: 1.5, minWidth: 180 },
      {
        field: 'customer_margin_pct',
        headerName: 'Dealer margin',
        width: 130,
        valueFormatter: (p) => (p.value == null ? '' : pctLabel(Number(p.value))),
      },
      {
        field: 'customer_rebate_pct',
        headerName: 'Rebate / support',
        width: 140,
        valueFormatter: (p) => (p.value == null ? '' : pctLabel(Number(p.value))),
      },
      {
        field: 'target_cover_weeks',
        headerName: 'Target cover',
        width: 130,
        valueFormatter: (p) => (p.value == null ? 'Not set' : `${p.value} weeks`),
      },
      ...factColumns.optionalColDefs,
      {
        headerName: '',
        width: 100,
        sortable: false,
        filter: false,
        cellRenderer: (p: ICellRendererParams<CustomerTermRow>) =>
          p.data ? (
            <Button size="small" onClick={() => openEdit(p.data!)} data-testid={`customer-terms-row-edit-${p.data.id}`}>
              Edit
            </Button>
          ) : null,
      },
    ],
    [factColumns.optionalColDefs],
  );

  return (
    <FundingChrome>
      <Alert severity="info" sx={{ mt: 2, mb: 2 }} data-testid="customer-terms-steward-guide">
        The planner&apos;s budget reservation uses each customer&apos;s and distributor&apos;s own terms. There is no
        company-wide default: an item without terms is left out and named. SKU assumptions are on Commercial planner.
      </Alert>
      <Box sx={{ mb: 3 }}>
        <TermProposalsPanel />
      </Box>
      <Box sx={{ mb: 1.5 }}>
      <ScopeBar
        chips={[]}
        savedViews={gridChrome.viewNames}
        savedView={gridChrome.active}
        onSavedView={gridChrome.selectView}
        filters={gridChrome.filters}
        trailing={
          <>
        {gridChrome.trailing}
        <FactColumnsButton
          gridId="customer-terms"
          onClick={factColumns.openPicker}
          count={factColumns.optionalFields.length}
        />
        <Button
          component={NextLink}
          href="/commercial-planner"
          variant="outlined"
          data-testid="customer-terms-sku-assumptions"
        >
          Open SKU assumptions
        </Button>
        <Button variant="contained" onClick={openAdd} data-testid="customer-terms-steward-add">
          Add terms
        </Button>
          </>
        }
      />
      </Box>
      <ModuleDataSection
        isLoading={isLoading}
        isError={isError}
        error={isError ? new Error(String((error as Error)?.message ?? 'Failed to load customer terms')) : null}
        onRetry={() => void refetch()}
        isEmpty={(data ?? []).length === 0}
        empty={{
          title: 'No customer commercial terms yet',
          description: 'Review a proposed customer above, or add terms by hand.',
          primary: { label: 'Add terms', onClick: openAdd },
        }}
      >
        <EnterpriseDataGrid
          ref={gridChrome.gridRef}
          rowData={data ?? []}
          columnDefs={columnDefs}
          height={560}
          gridOptions={{
            getRowId: (p) => String(p.data.id),
          }}
        />
      </ModuleDataSection>
      <FactColumnPicker {...factColumns.pickerProps} />

      <Dialog open={pickOpen} onClose={() => setPickOpen(false)} fullWidth maxWidth="sm">
        <DialogTitle>Add terms for a customer</DialogTitle>
        <DialogContent>
          <Box sx={{ pt: 1 }}>
            <EntitySearchAutocomplete<CustomerPick>
              label="Customer"
              value={null}
              onChange={(pick) => {
                if (!pick) return;
                setPickOpen(false);
                const saved = (data ?? []).find((row) => row.customer_id === pick.id);
                if (saved) openEdit(saved);
                else setTarget({ customerId: pick.id, customerName: pick.customer_name, termId: null });
              }}
              getOptionLabel={(o) => `${o.customer_code} — ${o.customer_name}`}
              fetchOptions={async (q, signal) => {
                const res = await apiGet<{ items: CustomerPick[] }>(
                  `/api/v1/customers?page=1&page_size=25&q=${encodeURIComponent(q)}`,
                  { signal },
                );
                return res.items ?? [];
              }}
            />
          </Box>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setPickOpen(false)}>Cancel</Button>
        </DialogActions>
      </Dialog>
      {target ? <CustomerTermsDialog key={target.customerId} target={target} onClose={() => setTarget(null)} /> : null}
    </FundingChrome>
  );
}

export default function CustomerCommercialTermsPage() {
  return <CustomerTermsEditor />;
}
