'use client';

import { useId, useState } from 'react';
import {
  Alert,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  LinearProgress,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TablePagination,
  TableRow,
  Typography,
} from '@mui/material';
import { useMutation } from '@tanstack/react-query';

import { apiGet, apiPost, safeDisplayError } from '@/lib/api';

const figureLabels = {
  units_sold: 'Units sold',
  reported_soh: 'On hand',
  in_transit_units: 'In transit',
  on_order_units: 'On order',
  unit_sell_price: 'Sell price',
  unit_promo_price: 'Promo price',
  realised_unit_price: 'Realised price',
  unit_cost: 'Cost',
  unit_mac: 'MAC',
};
type Figures = Record<keyof typeof figureLabels, number | null>;
type FactDetails = 'existing' | 'new';
const actions = {
  insert: 'Add',
  update: 'Update',
  retire: 'Replace older fact',
  clear_figures: 'Replace some older figures',
};

type ResidualPreview = {
  token: string;
  rows_to_load: number;
  rows_still_held: number;
  rows_with_steward_decisions: number;
  rows_matching_but_blocked: number;
  facts_to_insert: number;
  facts_to_update: number;
  older_facts_to_retire: number;
  older_facts_to_partly_replace: number;
  previous_last_report_received: string | null;
  last_report_received: string | null;
  report_weeks_to_mark_received: string[];
  file_period_changes: { filename: string; before: string | null; after: string }[];
  held_products: { token: string; rows: number }[];
  fact_changes: {
    action: keyof typeof actions;
    key: string;
    site: string | null;
    product_id: number;
    product: string | null;
    week: string;
    previous_vat_basis: string | null;
    vat_basis: string | null;
    before: Figures | null;
    after: Figures | null;
  }[];
};

function figureText(before: Figures | null, after: Figures | null) {
  const keys = Object.keys(figureLabels) as Array<keyof Figures>;
  return keys
    .filter((key) => before?.[key] !== after?.[key])
    .map((key) => {
      const value = (figures: Figures | null) =>
        figures?.[key]?.toLocaleString(undefined, { maximumFractionDigits: 4 }) ?? '—';
      return `${figureLabels[key]}: ${value(before)} → ${value(after)}`;
    })
    .join(' · ');
}

function vatBasisText(value: string | null) {
  if (value === 'ex_vat') return 'ex VAT';
  if (value === 'inc_vat' || value === 'incl_vat') return 'incl VAT';
  return value ?? '—';
}

export function CstResidualRecheckDialog({
  jobId,
  disabled,
  onQueued,
}: {
  jobId: number;
  disabled?: boolean;
  onQueued: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [page, setPage] = useState(0);
  const [pageSize, setPageSize] = useState(10);
  const [factDetails, setFactDetails] = useState<FactDetails | null>(null);
  const factTableId = useId();
  const preview = useMutation({
    mutationFn: () => apiGet<ResidualPreview>(`/api/v1/imports/jobs/${jobId}/cst-recheck-preview`),
  });
  const confirm = useMutation({
    mutationFn: (token: string) => apiPost(`/api/v1/imports/jobs/${jobId}/cst-load`, { preview_token: token }),
    onSuccess: () => {
      setOpen(false);
      onQueued();
    },
  });
  const result = preview.data;
  const factTotals = result ? [
    { label: 'New facts', count: result.facts_to_insert },
    { label: 'Existing facts to update', count: result.facts_to_update },
    { label: 'Older facts moving to history', count: result.older_facts_to_retire },
    { label: 'Older facts partly replaced', count: result.older_facts_to_partly_replace },
  ].filter(({ count }) => count > 0) : [];
  const existingFactCount = result
    ? result.facts_to_update + result.older_facts_to_retire + result.older_facts_to_partly_replace
    : 0;
  const detailRows = result && factDetails
    ? result.fact_changes.filter(({ action }) => (action === 'insert') === (factDetails === 'new'))
    : [];
  const freshnessChanges = result?.previous_last_report_received !== result?.last_report_received;
  const canApply = result && (
    result.rows_to_load > 0 || freshnessChanges || result.report_weeks_to_mark_received.length > 0 ||
    result.file_period_changes.length > 0
  );

  function runPreview() {
    setFactDetails(null);
    setPage(0);
    confirm.reset();
    preview.mutate();
  }

  function toggleFactDetails(kind: FactDetails) {
    setFactDetails((current) => current === kind ? null : kind);
    setPage(0);
  }

  return (
    <>
      <Button
        variant="outlined"
        disabled={disabled}
        onClick={() => {
          setOpen(true);
          runPreview();
        }}
      >
        Preview held rows
      </Button>
      <Dialog
        open={open}
        onClose={confirm.isPending ? undefined : () => setOpen(false)}
        fullWidth
        maxWidth={factDetails ? 'lg' : 'sm'}
      >
        <DialogTitle>Re-check held sell-through rows</DialogTitle>
        <DialogContent dividers>
          <Stack spacing={2}>
            {preview.isPending ? <LinearProgress aria-label="Preparing preview" /> : null}
            {preview.error ? <Alert severity="error">{safeDisplayError(preview.error)}</Alert> : null}
            {confirm.error ? <Alert severity="error">{safeDisplayError(confirm.error)}</Alert> : null}
            {result && !preview.isPending ? (
              <>
                <Alert severity="info">
                  {result.rows_to_load.toLocaleString()} rows ready to load ·{' '}
                  {result.rows_still_held.toLocaleString()} still held for review
                </Alert>
                {result.rows_matching_but_blocked ? (
                  <Typography variant="body2">
                    {result.rows_matching_but_blocked.toLocaleString()} matched rows stayed held because their
                    facts could not be safely loaded on this job.
                  </Typography>
                ) : null}
                {result.rows_with_steward_decisions ? (
                  <Typography variant="body2">
                    {result.rows_with_steward_decisions.toLocaleString()} held rows already have a steward decision.
                  </Typography>
                ) : null}
                {factTotals.length ? (
                  <Stack component="ul" spacing={0.5} sx={{ m: 0, pl: 2.5 }}>
                    {factTotals.map(({ label, count }) => (
                      <Typography component="li" variant="body2" key={label}>
                        {label} <strong>{count.toLocaleString()}</strong>
                      </Typography>
                    ))}
                  </Stack>
                ) : null}
                {freshnessChanges ? (
                  <Typography variant="body2">
                    Last report received: {result.previous_last_report_received ?? '—'} → {result.last_report_received}
                  </Typography>
                ) : null}
                {result.file_period_changes.map(({ filename, before, after }) => (
                  <Typography key={filename} variant="body2">
                    Latest week in {filename}: {before ?? '—'} → {after}
                  </Typography>
                ))}
                {result.report_weeks_to_mark_received.length ? (
                  <details>
                    <summary>{result.report_weeks_to_mark_received.length} weeks to mark received</summary>
                    <Typography variant="body2">{result.report_weeks_to_mark_received.join(', ')}</Typography>
                  </details>
                ) : null}
                {result.held_products.length ? (
                  <details>
                    <summary>{result.held_products.length} product tokens still to review</summary>
                    <ul>
                      {result.held_products.map(({ token, rows }) => (
                        <li key={token}>{token} · {rows.toLocaleString()} {rows === 1 ? 'row' : 'rows'}</li>
                      ))}
                    </ul>
                  </details>
                ) : null}
                {result.fact_changes.length ? (
                  <Stack spacing={0.5}>
                    <Typography variant="body2" color="text.secondary">
                      Review the totals and report dates above. Open details if you need to inspect individual facts.
                    </Typography>
                    <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap>
                      {existingFactCount ? (
                        <Button
                          size="small"
                          aria-expanded={factDetails === 'existing'}
                          aria-controls={factDetails === 'existing' ? factTableId : undefined}
                          onClick={() => toggleFactDetails('existing')}
                        >
                          Existing fact details ({existingFactCount.toLocaleString()})
                        </Button>
                      ) : null}
                      {result.facts_to_insert ? (
                        <Button
                          size="small"
                          aria-expanded={factDetails === 'new'}
                          aria-controls={factDetails === 'new' ? factTableId : undefined}
                          onClick={() => toggleFactDetails('new')}
                        >
                          New fact details ({result.facts_to_insert.toLocaleString()})
                        </Button>
                      ) : null}
                    </Stack>
                  </Stack>
                ) : null}
                {detailRows.length ? (
                  <>
                    <TableContainer id={factTableId} sx={{ maxHeight: 360 }}>
                      <Table size="small" stickyHeader aria-label="Proposed fact changes">
                        <TableHead>
                          <TableRow>
                            {['Change', 'Store', 'Product', 'Week', 'Figures before and after'].map((header) => (
                              <TableCell key={header}>{header}</TableCell>
                            ))}
                          </TableRow>
                        </TableHead>
                        <TableBody>
                          {detailRows.slice(page * pageSize, (page + 1) * pageSize).map((change) => (
                            <TableRow key={change.key}>
                              <TableCell>{actions[change.action]}</TableCell>
                              <TableCell>{change.site ?? 'All stores'}</TableCell>
                              <TableCell>{change.product ?? change.product_id}</TableCell>
                              <TableCell>{change.week}</TableCell>
                              <TableCell>
                                {figureText(change.before, change.after) || 'Figures unchanged'}
                                {change.previous_vat_basis !== change.vat_basis ? (
                                  <Typography variant="caption" display="block">
                                    VAT basis: {vatBasisText(change.previous_vat_basis)} → {vatBasisText(change.vat_basis)}
                                  </Typography>
                                ) : change.vat_basis ? ` (${vatBasisText(change.vat_basis)})` : ''}
                              </TableCell>
                            </TableRow>
                          ))}
                        </TableBody>
                      </Table>
                    </TableContainer>
                    <TablePagination
                      component="div"
                      count={detailRows.length}
                      page={page}
                      rowsPerPage={pageSize}
                      rowsPerPageOptions={[10, 25, 50]}
                      onPageChange={(_, next) => setPage(next)}
                      onRowsPerPageChange={(event) => {
                        setPageSize(Number(event.target.value));
                        setPage(0);
                      }}
                    />
                  </>
                ) : null}
              </>
            ) : null}
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button disabled={confirm.isPending} onClick={() => setOpen(false)}>Close</Button>
          <Button disabled={preview.isPending || confirm.isPending} onClick={runPreview}>Refresh preview</Button>
          <Button
            variant="contained"
            disabled={!canApply || disabled || preview.isPending || confirm.isPending || !!confirm.error}
            onClick={() => result && confirm.mutate(result.token)}
          >
            {confirm.isPending ? 'Queuing…' : 'Confirm changes'}
          </Button>
        </DialogActions>
      </Dialog>
    </>
  );
}
