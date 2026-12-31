'use client';

import {
  Alert,
  Box,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  FormControl,
  InputLabel,
  MenuItem,
  Select,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableRow,
  Typography,
} from '@mui/material';
import type { ColDef, GridApi } from 'ag-grid-community';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useMemo, useState } from 'react';

import { EnterpriseDataGrid } from '@/components/EnterpriseDataGrid';
import { ModuleDataSection } from '@/components/ModuleDataSection';
import { OPS_LIST_GRID_PAGINATION } from '@/features/shell/opsListGridPagination';
import { apiGet, apiPost, safeDisplayError } from '@/lib/api';

const IMPORTERS = [
  { key: 'customer_sell_through', label: 'Customer sell-through', account: 'Customer' },
  { key: 'shipments', label: 'Shipments', account: 'Distributor' },
  { key: 'distributor_sales', label: 'Distributor sales and stock', account: 'Distributor' },
  { key: 'line_ups', label: 'Line-ups', account: 'Distributor' },
] as const;

type ImporterKey = (typeof IMPORTERS)[number]['key'];

type CodeRow = {
  key: string;
  stamp: string;
  code: string;
  account: string | null;
  step: string;
  note: string | null;
  product: string | null;
  part_number: string | null;
  rows: number;
  units: number;
  facts_new: number;
  facts_changed: number;
  job_ids: number[];
};

type Listed = {
  label: string;
  open_rows: number;
  rows: number;
  units: number;
  codes: CodeRow[];
  left_out: { reason: string; label: string; rows: number }[];
};

type OtherRow = {
  key: string;
  code: string;
  account: string | null;
  rows: number;
  job_ids: number[];
  stored_product: string | null;
  stored_part_number: string | null;
  product: string | null;
  part_number: string | null;
};

type Step = {
  fill_id: number;
  filled_at: string;
  filled_by: string;
  codes: number;
  rows: number;
  units: number;
  undone_at: string | null;
  undone_by: string | null;
};

const num = (v: unknown) => new Intl.NumberFormat().format(Number(v ?? 0));
const when = (v: string | null) => (v ? new Date(v).toLocaleString() : '');
const count = (n: number, one: string) => `${num(n)} ${one}${n === 1 ? '' : 's'}`;
const total = (rows: CodeRow[], field: 'rows' | 'units' | 'facts_new' | 'facts_changed') =>
  rows.reduce((sum, r) => sum + r[field], 0);
const numeric = { type: 'numericColumn', valueFormatter: (p: { value?: unknown }) => num(p.value) };

/** Stored rows without a product that would get one now: list, pick, confirm, undo (BACKLOG-347). */
export function StoredRowFillView() {
  const [importer, setImporter] = useState<ImporterKey>('customer_sell_through');
  const [grid, setGrid] = useState<GridApi<CodeRow> | null>(null);
  const [selected, setSelected] = useState<CodeRow[]>([]);
  const [confirm, setConfirm] = useState<CodeRow[] | null>(null);
  const [undoStep, setUndoStep] = useState<Step | null>(null);
  const [showOther, setShowOther] = useState(false);
  const [banner, setBanner] = useState<{ severity: 'success' | 'error'; text: string } | null>(null);
  const queryClient = useQueryClient();
  const root = '/api/v1/product-master-gaps/stored-rows';
  const accountName = IMPORTERS.find((i) => i.key === importer)?.account ?? 'Customer';

  const list = useQuery({
    queryKey: ['stored-rows', importer, 'list'],
    queryFn: () => apiGet<Listed>(`${root}/${importer}`),
    refetchOnWindowFocus: false,
  });
  const steps = useQuery({
    queryKey: ['stored-rows', importer, 'steps'],
    queryFn: () => apiGet<{ steps: Step[] }>(`${root}/${importer}/steps`),
    refetchOnWindowFocus: false,
  });
  const other = useQuery({
    queryKey: ['stored-rows', importer, 'other'],
    queryFn: () => apiGet<{ rows: number; codes: OtherRow[] }>(`${root}/${importer}/other-products`),
    enabled: showOther,
    refetchOnWindowFocus: false,
  });

  const afterChange = () => {
    grid?.deselectAll();
    setSelected([]);
    setConfirm(null);
    setUndoStep(null);
    void queryClient.invalidateQueries({ queryKey: ['stored-rows'] });
    void queryClient.invalidateQueries({ queryKey: ['product-master-gaps'] });
    void queryClient.invalidateQueries({ queryKey: ['imports'] });
  };
  const onError = (err: unknown) => {
    setBanner({ severity: 'error', text: safeDisplayError(err) });
    afterChange();
  };
  const fill = useMutation({
    mutationFn: (codes: CodeRow[]) =>
      apiPost<Step>(`${root}/${importer}/fill`, {
        picks: codes.map(({ key, stamp }) => ({ key, stamp })),
        confirm: true,
      }),
    onSuccess: (done) => {
      setBanner({
        severity: 'success',
        text: `Filled ${count(done.rows, 'row')} of ${count(done.codes, 'code')}. You can undo this step below.`,
      });
      afterChange();
    },
    onError,
  });
  const undo = useMutation({
    mutationFn: (step: Step) => apiPost<unknown>(`${root}/steps/${step.fill_id}/undo`),
    onSuccess: () => {
      setBanner({ severity: 'success', text: 'The step is undone. Every row is as it was before.' });
      afterChange();
    },
    onError,
  });

  const columns = useMemo<ColDef<CodeRow>[]>(
    () => [
      { field: 'code', headerName: 'Code in the file', flex: 1, minWidth: 160 },
      { field: 'account', headerName: accountName, width: 170 },
      { field: 'product', headerName: 'Product it would get', flex: 1, minWidth: 180 },
      { field: 'part_number', headerName: 'Part number', width: 160 },
      { field: 'step', headerName: 'Matched by', width: 150 },
      { field: 'rows', headerName: 'Rows', width: 100, ...numeric },
      { field: 'units', headerName: 'Units in the rows', width: 150, ...numeric },
      { field: 'facts_new', headerName: 'New figures', width: 130, ...numeric },
      { field: 'facts_changed', headerName: 'Changed figures', width: 150, ...numeric },
      { field: 'job_ids', headerName: 'Jobs', width: 120, valueFormatter: (p) => (p.value as number[])?.join(', ') ?? '' },
      { field: 'note', headerName: 'Note', width: 200 },
    ],
    [accountName],
  );
  const otherColumns = useMemo<ColDef<OtherRow>[]>(
    () => [
      { field: 'code', headerName: 'Code in the file', flex: 1, minWidth: 160 },
      { field: 'account', headerName: accountName, width: 170 },
      { field: 'stored_product', headerName: 'Product now', flex: 1, minWidth: 170 },
      { field: 'stored_part_number', headerName: 'Part number now', width: 160 },
      { field: 'product', headerName: 'Product today’s match gives', flex: 1, minWidth: 190 },
      { field: 'part_number', headerName: 'Part number today', width: 160 },
      { field: 'rows', headerName: 'Rows', width: 100, ...numeric },
      { field: 'job_ids', headerName: 'Jobs', width: 120, valueFormatter: (p) => (p.value as number[])?.join(', ') ?? '' },
    ],
    [accountName],
  );
  const gridOptions = useMemo(
    () => ({
      getRowId: (p: { data: CodeRow }) => p.data.key,
      rowSelection: {
        mode: 'multiRow' as const,
        checkboxes: true,
        headerCheckbox: true,
        enableClickSelection: false,
      },
      onGridReady: (e: { api: GridApi<CodeRow> }) => setGrid(e.api),
      onSelectionChanged: (e: { api: GridApi<CodeRow> }) => setSelected(e.api.getSelectedRows()),
      ...OPS_LIST_GRID_PAGINATION,
    }),
    [],
  );
  const otherOptions = useMemo(
    () => ({ getRowId: (p: { data: OtherRow }) => p.data.key, ...OPS_LIST_GRID_PAGINATION }),
    [],
  );
  const busy = fill.isPending || undo.isPending;

  return (
    <Stack spacing={2}>
      <Alert severity="info">
        Rows that were loaded without a product and would get one with today’s catalogue. Pick codes and confirm;
        only rows without a product change. Each step can be undone as a whole.
      </Alert>
      {banner ? (
        <Alert severity={banner.severity} onClose={() => setBanner(null)} data-testid="srf-banner">
          {banner.text}
        </Alert>
      ) : null}

      <Stack direction={{ xs: 'column', md: 'row' }} spacing={2} alignItems={{ md: 'center' }}>
        <FormControl size="small" sx={{ minWidth: 240 }}>
          <InputLabel id="srf-importer">Import</InputLabel>
          <Select
            labelId="srf-importer"
            label="Import"
            value={importer}
            disabled={busy}
            onChange={(e) => {
              setImporter(e.target.value as ImporterKey);
              setSelected([]);
              setShowOther(false);
              setBanner(null);
            }}
          >
            {IMPORTERS.map((i) => (
              <MenuItem key={i.key} value={i.key}>
                {i.label}
              </MenuItem>
            ))}
          </Select>
        </FormControl>
        <Button
          size="small"
          variant="contained"
          disabled={selected.length === 0 || busy || list.isFetching}
          onClick={() => setConfirm(selected)}
          data-testid="srf-fill"
        >
          Fill selected ({selected.length})
        </Button>
      </Stack>

      {list.data ? (
        <Box data-testid="srf-summary">
          <Typography variant="body2">
            {count(list.data.codes.length, 'code')} · {count(list.data.rows, 'row')} · {num(list.data.units)} units in
            these rows, of {count(list.data.open_rows, 'loaded row')} without a product
          </Typography>
          {list.data.left_out.map((x) => (
            <Typography key={x.reason} variant="body2" color="text.secondary">
              Left out: {count(x.rows, 'row')}. {x.label}.
            </Typography>
          ))}
        </Box>
      ) : null}

      <ModuleDataSection
        isLoading={list.isLoading}
        isError={list.isError}
        error={list.error}
        onRetry={() => void list.refetch()}
        isEmpty={Boolean(list.data && list.data.codes.length === 0)}
        empty={{ title: 'Nothing to fill', description: 'No loaded row without a product would get one now.' }}
      >
        <Box data-testid="srf-grid">
          <EnterpriseDataGrid
            key={importer}
            rowData={list.data?.codes ?? []}
            columnDefs={columns}
            height={480}
            gridOptions={gridOptions}
          />
        </Box>
      </ModuleDataSection>

      <Typography variant="h6">Earlier steps</Typography>
      <ModuleDataSection
        isLoading={steps.isLoading}
        isError={steps.isError}
        error={steps.error}
        onRetry={() => void steps.refetch()}
        isEmpty={Boolean(steps.data && steps.data.steps.length === 0)}
        empty={{ title: 'No steps yet', description: 'Rows you fill appear here, with an undo.' }}
      >
        <Table size="small" aria-label="Earlier steps">
          <TableHead>
            <TableRow>
              <TableCell>When</TableCell>
              <TableCell>Who</TableCell>
              <TableCell align="right">Codes</TableCell>
              <TableCell align="right">Rows</TableCell>
              <TableCell align="right">Units in the rows</TableCell>
              <TableCell>Undo</TableCell>
            </TableRow>
          </TableHead>
          <TableBody>
            {(steps.data?.steps ?? []).map((s) => (
              <TableRow key={s.fill_id}>
                <TableCell>{when(s.filled_at)}</TableCell>
                <TableCell>{s.filled_by}</TableCell>
                <TableCell align="right">{num(s.codes)}</TableCell>
                <TableCell align="right">{num(s.rows)}</TableCell>
                <TableCell align="right">{num(s.units)}</TableCell>
                <TableCell>
                  {s.undone_at ? (
                    `Undone by ${s.undone_by}, ${when(s.undone_at)}`
                  ) : (
                    <Button size="small" disabled={busy} onClick={() => setUndoStep(s)}>
                      Undo
                    </Button>
                  )}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </ModuleDataSection>

      <Typography variant="h6">Rows that have another product today</Typography>
      <Typography variant="body2" color="text.secondary">
        These rows have a product, and today’s match gives another one. This list only shows them; nothing here
        changes them. It can take up to half a minute to open.
      </Typography>
      {showOther ? (
        <ModuleDataSection
          isLoading={other.isLoading}
          isError={other.isError}
          error={other.error}
          onRetry={() => void other.refetch()}
          isEmpty={Boolean(other.data && other.data.codes.length === 0)}
          empty={{ title: 'None', description: 'Every stored product is the one today’s match gives.' }}
        >
          <Box data-testid="srf-other-grid">
            <EnterpriseDataGrid
              key={importer}
              rowData={other.data?.codes ?? []}
              columnDefs={otherColumns}
              height={400}
              gridOptions={otherOptions}
            />
          </Box>
        </ModuleDataSection>
      ) : (
        <Box>
          <Button size="small" variant="outlined" onClick={() => setShowOther(true)}>
            Show the list
          </Button>
        </Box>
      )}

      <Dialog open={confirm != null} onClose={() => !busy && setConfirm(null)} maxWidth="sm" fullWidth>
        <DialogTitle>Fill {count(confirm?.length ?? 0, 'code')}?</DialogTitle>
        <DialogContent dividers>
          <Typography variant="body2" data-testid="srf-confirm-text">
            {count(total(confirm ?? [], 'rows'), 'row')} with {num(total(confirm ?? [], 'units'))} units in them get a product:{' '}
            {count(total(confirm ?? [], 'facts_new'), 'figure')} new,{' '}
            {count(total(confirm ?? [], 'facts_changed'), 'figure')} changed. When two files hold the same week, only
            the newest figure counts. If anything changed since the list was opened, nothing is filled.
          </Typography>
        </DialogContent>
        <DialogActions>
          <Button disabled={busy} onClick={() => setConfirm(null)}>
            Cancel
          </Button>
          <Button variant="contained" disabled={busy} onClick={() => confirm && fill.mutate(confirm)}>
            {fill.isPending ? 'Filling…' : 'Fill'}
          </Button>
        </DialogActions>
      </Dialog>

      <Dialog open={undoStep != null} onClose={() => !busy && setUndoStep(null)} maxWidth="sm" fullWidth>
        <DialogTitle>Undo this step?</DialogTitle>
        <DialogContent dividers>
          <Typography variant="body2">
            {count(undoStep?.rows ?? 0, 'row')} of {count(undoStep?.codes ?? 0, 'code')} lose their product again, and
            the figures from before come back.
          </Typography>
        </DialogContent>
        <DialogActions>
          <Button disabled={busy} onClick={() => setUndoStep(null)}>
            Cancel
          </Button>
          <Button variant="contained" disabled={busy} onClick={() => undoStep && undo.mutate(undoStep)}>
            {undo.isPending ? 'Undoing…' : 'Undo the step'}
          </Button>
        </DialogActions>
      </Dialog>
    </Stack>
  );
}
