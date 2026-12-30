'use client';

import {
  Alert,
  Box,
  Button,
  Checkbox,
  Chip,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  FormControl,
  FormControlLabel,
  InputLabel,
  MenuItem,
  Select,
  Stack,
  Typography,
} from '@mui/material';
import type { ColDef, GridApi, ICellRendererParams } from 'ag-grid-community';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import Link from 'next/link';
import { useMemo, useState } from 'react';

import { EnterpriseDataGrid } from '@/components/EnterpriseDataGrid';
import { ModuleDataSection } from '@/components/ModuleDataSection';
import { OPS_LIST_GRID_PAGINATION } from '@/features/shell/opsListGridPagination';
import { apiGet, apiPost, safeDisplayError } from '@/lib/api';

type GapRow = {
  token: string;
  row_id?: string;
  scope_key?: string;
  sources: string[];
  // matched: the row has its product; the line only tells a person how it was matched
  status: 'unresolved' | 'ignored' | 'matched';
  resolution_statuses: string[];
  occurrence_count: number;
  quantity_impact: number;
  staging_line_count?: number;
  staging_units?: number;
  fact_units?: number;
  count_basis?: string;
  actionable?: boolean;
  category?: string;
  candidate_id?: number | null;
  identifier_type?: string | null;
  customer_label?: string | null;
  sample_identifiers: string;
  first_seen: string | null;
  last_seen: string | null;
  affected_job_ids: number[];
  deep_link: { href: string; label: string };
};

type ScanResponse = {
  matched_count: number;
  scanned_tokens: number;
  total_tokens?: number;
  scanned_through?: number;
  next_cursor?: string | null;
  truncated?: boolean;
};

type WorklistResponse = {
  rows: GapRow[];
  total: number;
  truncated: boolean;
  data_unavailable: boolean;
};

type PreviewItem = {
  token: string;
  candidate_id?: number;
  source?: string;
  matched?: boolean;
  product_id?: number;
  match_tier?: string;
  reason?: string;
  counts?: {
    shipment: number;
    dsi_staging: number;
    cpor_claim: number;
    cst_staging?: number;
    dsi_facts: number;
  };
  flags?: string[];
  flag_detail?: string | null;
  affected_job_ids?: number[];
};

type PreviewResponse = {
  items: PreviewItem[];
  matched_count: number;
  unmatched_count: number;
};

type ApplyResponse = {
  ok: boolean;
  applied: boolean;
  summary?: { tokens: number; repointed: number; skipped: number };
};

function previewTokenLabel(token: string): string {
  const head = token.slice(0, 64);
  if (token.length > 65 && token[64] === ':' && /^[0-9A-F]{64}$/.test(head)) {
    return token.slice(65);
  }
  return token;
}

export function ProductMasterGapWorklistView() {
  const [source, setSource] = useState<'all' | 'shipment' | 'dsi' | 'cpor_claim' | 'cst'>('all');
  const [status, setStatus] = useState<'all' | 'unresolved' | 'ignored'>('all');
  const [selectedCount, setSelectedCount] = useState(0);
  const [gridApi, setGridApi] = useState<GridApi<GapRow> | null>(null);
  const [previewOpen, setPreviewOpen] = useState(false);
  const [preview, setPreview] = useState<PreviewResponse | null>(null);
  const [writeAlias, setWriteAlias] = useState(true);
  const [banner, setBanner] = useState<{ severity: 'info' | 'success' | 'warning' | 'error'; text: string } | null>(
    null,
  );
  const [scanCursor, setScanCursor] = useState<string | null>(null);
  const [jobList, setJobList] = useState<{ label: string; hrefFor: (id: number) => string; ids: number[] } | null>(
    null,
  );
  const queryClient = useQueryClient();

  const q = useQuery({
    queryKey: ['product-master-gaps', source, status],
    queryFn: () => {
      const params = new URLSearchParams();
      if (source !== 'all') params.set('source', source);
      if (status !== 'all') params.set('status', status);
      const qs = params.toString();
      return apiGet<WorklistResponse>(`/api/v1/product-master-gaps/worklist${qs ? `?${qs}` : ''}`);
    },
  });

  const scanMut = useMutation({
    mutationFn: (after: string | null) => {
      const params = new URLSearchParams();
      if (after) params.set('after_token', after);
      const qs = params.toString();
      return apiPost<ScanResponse>(`/api/v1/product-master-gaps/scan${qs ? `?${qs}` : ''}`);
    },
    onSuccess: (data) => {
      const seen = data.scanned_through ?? data.scanned_tokens;
      const total = data.total_tokens ?? data.scanned_tokens;
      setScanCursor(data.next_cursor ?? null);
      setBanner({
        severity: 'info',
        text: `Scan complete: scanned ${seen} of ${total}. ${data.matched_count} now match Product Master.`,
      });
    },
    onError: (err) => setBanner({ severity: 'error', text: safeDisplayError(err) }),
  });

  const previewMut = useMutation({
    mutationFn: (body: { tokens: string[]; candidate_ids: number[] }) =>
      apiPost<PreviewResponse>('/api/v1/product-master-gaps/preview', body),
    onSuccess: (data) => {
      setPreview(data);
      setPreviewOpen(true);
      setBanner(null);
    },
    onError: (err) => setBanner({ severity: 'error', text: safeDisplayError(err) }),
  });

  const applyMut = useMutation({
    mutationFn: (body: { tokens: string[]; candidate_ids: number[] }) =>
      apiPost<ApplyResponse>('/api/v1/product-master-gaps/apply', {
        tokens: body.tokens,
        candidate_ids: body.candidate_ids,
        confirm: true,
        write_alias: writeAlias,
      }),
    onSuccess: (data) => {
      const s = data.summary;
      setBanner({
        severity: 'success',
        text: s
          ? `Resolved ${s.repointed} token(s); skipped ${s.skipped}.`
          : 'Catalogue gap resolve applied.',
      });
      setPreviewOpen(false);
      setPreview(null);
      gridApi?.deselectAll();
      setSelectedCount(0);
      void queryClient.invalidateQueries({ queryKey: ['product-master-gaps'] });
      void queryClient.invalidateQueries({ queryKey: ['imports', 'cst-candidates'] });
      void queryClient.invalidateQueries({ queryKey: ['imports', 'cst-candidate-counts'] });
      void queryClient.invalidateQueries({ queryKey: ['imports', 'cst-mapping-state'] });
    },
    onError: (err) => setBanner({ severity: 'error', text: safeDisplayError(err) }),
  });

  const columnDefs = useMemo<ColDef<GapRow>[]>(
    () => [
      { field: 'token', headerName: 'Product token', flex: 1, minWidth: 160 },
      { field: 'identifier_type', headerName: 'Identifier', width: 130 },
      { field: 'customer_label', headerName: 'Customer', width: 160 },
      {
        field: 'sources',
        headerName: 'Source(s)',
        width: 150,
        valueFormatter: (p) => (p.value as string[] | undefined)?.join(', ') ?? '',
      },
      {
        field: 'status',
        headerName: 'Status',
        width: 110,
        cellRenderer: (p: ICellRendererParams<GapRow>) => {
          const v = p.data?.status;
          if (!v) return null;
          return (
            <Chip
              size="small"
              label={v}
              color={v === 'ignored' ? 'default' : v === 'matched' ? 'info' : 'warning'}
              variant={v === 'ignored' || v === 'matched' ? 'outlined' : 'filled'}
            />
          );
        },
      },
      {
        field: 'resolution_statuses',
        headerName: 'Resolution detail',
        width: 160,
        valueFormatter: (p) => (p.value as string[] | undefined)?.join(', ') ?? '',
      },
      {
        colId: 'staging_lines',
        headerName: 'Staging lines',
        width: 130,
        type: 'numericColumn',
        valueGetter: (p) => p.data?.staging_line_count ?? p.data?.occurrence_count ?? 0,
      },
      {
        colId: 'staging_units',
        headerName: 'Staging units',
        width: 130,
        type: 'numericColumn',
        valueGetter: (p) => p.data?.staging_units ?? p.data?.quantity_impact ?? 0,
        valueFormatter: (p) => new Intl.NumberFormat().format(Math.round(Number(p.value ?? 0))),
      },
      { field: 'count_basis', headerName: 'Basis', width: 160 },
      { field: 'sample_identifiers', headerName: 'Sample IDs', flex: 1, minWidth: 160 },
      {
        field: 'affected_job_ids',
        headerName: 'Jobs',
        width: 100,
        valueFormatter: (p) => (p.value as number[] | undefined)?.join(', ') ?? '',
      },
      {
        colId: 'action',
        headerName: 'Steward',
        width: 130,
        cellRenderer: (p: ICellRendererParams<GapRow>) => {
          const link = p.data?.deep_link;
          const ids = p.data?.affected_job_ids ?? [];
          if (!link) return null;
          if (ids.length > 1) {
            const hrefFor = (id: number) => link.href.replace(/job(?:_id)?=\d+/, (hit) => hit.replace(/\d+$/, String(id)));
            return (
              <Button
                size="small"
                variant="text"
                onClick={() => setJobList({ label: link.label, hrefFor, ids: [...ids].sort((a, b) => b - a) })}
              >
                {ids.length} jobs
              </Button>
            );
          }
          return (
            <Button size="small" component={Link} href={link.href} variant="text">
              {link.label}
            </Button>
          );
        },
      },
    ],
    [],
  );

  const gridOptions = useMemo(
    () => ({
      getRowId: (p: { data: GapRow }) =>
        p.data.row_id || `${p.data.sources?.[0] ?? 'gap'}:${p.data.candidate_id ?? p.data.token}`,
      rowSelection: {
        mode: 'multiRow' as const,
        checkboxes: true,
        headerCheckbox: true,
        enableClickSelection: false,
      },
      onGridReady: (e: { api: GridApi<GapRow> }) => setGridApi(e.api),
      onSelectionChanged: (e: { api: GridApi<GapRow> }) => {
        setSelectedCount(e.api.getSelectedRows().length);
      },
      ...OPS_LIST_GRID_PAGINATION,
    }),
    [],
  );

  const job310Count = useMemo(
    () => (q.data?.rows ?? []).filter((r) => r.affected_job_ids.includes(310)).length,
    [q.data?.rows],
  );

  const gapSummary = useMemo(() => {
    const rows = q.data?.rows ?? [];
    const gaps = rows.filter(
      (r) => r.actionable !== false && r.category !== 'warning' && r.category !== 'not_a_gap',
    ).length;
    const other = rows.length - gaps;
    return `${gaps} catalogue gap${gaps === 1 ? '' : 's'}${other ? ` · ${other} not actionable` : ''}`;
  }, [q.data?.rows]);

  const selectedPayload = () => {
    const tokens: string[] = [];
    const candidateIds: number[] = [];
    for (const row of gridApi?.getSelectedRows() ?? []) {
      if (row.actionable === false) continue;
      if (row.candidate_id != null && (row.sources.includes('cst') || row.sources.includes('dsi'))) {
        candidateIds.push(row.candidate_id);
      } else if (row.scope_key || row.token) {
        tokens.push(row.scope_key || row.token);
      }
    }
    return { tokens, candidate_ids: candidateIds };
  };

  const applyPayload = () => {
    const tokens: string[] = [];
    const candidateIds: number[] = [];
    for (const item of matchedPreview) {
      if (item.candidate_id != null && (item.source === 'cst' || item.source === 'dsi')) {
        candidateIds.push(item.candidate_id);
      } else if (item.token) {
        tokens.push(item.token);
      }
    }
    return { tokens, candidate_ids: candidateIds };
  };

  const matchedPreview = (preview?.items ?? []).filter((i) => i.matched);
  const unmatchedPreview = (preview?.items ?? []).filter((i) => !i.matched);
  const hasDsiFactsFlag = (preview?.items ?? []).some((i) =>
    (i.flags ?? []).includes('dsi_facts_repoint_deferred'),
  );

  return (
    <Stack spacing={2}>
      <Alert severity="info">
        Catalogue gaps across shipment evidence, DSI staging, customer sell-through, and CPOR claims. Select
        tokens → Preview → Confirm resolve. This surface never creates Product Master rows; DSI facts are
        not rewritten (FLAG only).
      </Alert>
      {banner ? (
        <Alert severity={banner.severity} onClose={() => setBanner(null)} data-testid="pmg-banner">
          {banner.text}
        </Alert>
      ) : null}

      <Stack direction={{ xs: 'column', md: 'row' }} spacing={2} flexWrap="wrap" useFlexGap alignItems="center">
        <FormControl size="small" sx={{ minWidth: 140 }}>
          <InputLabel id="pmg-source">Source</InputLabel>
          <Select
            labelId="pmg-source"
            label="Source"
            value={source}
            onChange={(e) => setSource(e.target.value as typeof source)}
          >
            <MenuItem value="all">All</MenuItem>
            <MenuItem value="shipment">Shipment</MenuItem>
            <MenuItem value="dsi">DSI</MenuItem>
            <MenuItem value="cpor_claim">CPOR claim</MenuItem>
            <MenuItem value="cst">Sell-through</MenuItem>
          </Select>
        </FormControl>
        <FormControl size="small" sx={{ minWidth: 140 }}>
          <InputLabel id="pmg-status">Status</InputLabel>
          <Select
            labelId="pmg-status"
            label="Status"
            value={status}
            onChange={(e) => setStatus(e.target.value as typeof status)}
          >
            <MenuItem value="all">All</MenuItem>
            <MenuItem value="unresolved">Unresolved</MenuItem>
            <MenuItem value="ignored">Ignored</MenuItem>
          </Select>
        </FormControl>
        <Button
          size="small"
          variant="outlined"
          onClick={() => {
            setScanCursor(null);
            scanMut.mutate(null);
          }}
          disabled={scanMut.isPending}
          data-testid="pmg-scan"
        >
          Scan for matches
        </Button>
        {scanCursor ? (
          <Button
            size="small"
            variant="outlined"
            onClick={() => scanMut.mutate(scanCursor)}
            disabled={scanMut.isPending}
            data-testid="pmg-scan-continue"
          >
            Continue scan
          </Button>
        ) : null}
        <Button
          size="small"
          variant="contained"
          onClick={() => {
            const payload = selectedPayload();
            if (!payload.tokens.length && !payload.candidate_ids.length) {
              setBanner({ severity: 'warning', text: 'Select at least one catalogue gap.' });
              return;
            }
            previewMut.mutate(payload);
          }}
          disabled={selectedCount === 0 || previewMut.isPending}
          data-testid="pmg-preview-resolve"
        >
          Preview resolve ({selectedCount})
        </Button>
      </Stack>

      {q.data ? (
        <Typography variant="body2" color="text.secondary" data-testid="pmg-summary">
          {gapSummary}
          {job310Count > 0 ? ` · ${job310Count} touching job 310` : ''}
          {q.data.truncated ? ' (truncated)' : ''}
        </Typography>
      ) : null}

      <ModuleDataSection
        isLoading={q.isLoading}
        isError={q.isError}
        error={q.error}
        onRetry={() => void q.refetch()}
        isEmpty={Boolean(q.data && q.data.rows.length === 0)}
        empty={{
          title: 'No unresolved product tokens',
          description: 'All imported product identifiers resolved to Product Master for the current filters.',
        }}
      >
        <Box data-testid="pmg-grid">
          <EnterpriseDataGrid
            rowData={q.data?.rows ?? []}
            columnDefs={columnDefs}
            height={560}
            gridOptions={gridOptions}
          />
        </Box>
      </ModuleDataSection>

      <Dialog open={previewOpen} onClose={() => setPreviewOpen(false)} maxWidth="md" fullWidth>
        <DialogTitle>Confirm catalogue gap resolve</DialogTitle>
        <DialogContent dividers>
          <Stack spacing={2}>
            <Typography variant="body2">
              Matched {preview?.matched_count ?? 0} · unmatched {preview?.unmatched_count ?? 0}. Apply
              updates shipment lines, distributor-sales staging lines, sell-through staging lines, and claim
              lines. A row is resolved only when at least one of its own lines changes. This never creates
              products.
            </Typography>
            {hasDsiFactsFlag ? (
              <Alert severity="warning">
                Already-applied distributor sell-out and inventory rows are not rewritten. Staged name matches are
                resolved; leftovers stay flagged, not blocked.
              </Alert>
            ) : null}
            <FormControlLabel
              control={
                <Checkbox checked={writeAlias} onChange={(e) => setWriteAlias(e.target.checked)} />
              }
              label="Write a ProductAlias when a shipment, DSI or claim token updates lines. Sell-through keeps the customer article alias only."
            />
            {matchedPreview.map((item) => (
              <Box
                key={`${item.source ?? 'token'}:${item.candidate_id ?? item.token}`}
                sx={{ borderBottom: 1, borderColor: 'divider', pb: 1 }}
              >
                <Typography variant="subtitle2">
                  {previewTokenLabel(item.token)} → product #{item.product_id} ({item.match_tier})
                </Typography>
                <Typography variant="caption" color="text.secondary">
                  shipment {item.counts?.shipment ?? 0} lines · DSI {item.counts?.dsi_staging ?? 0} lines ·
                  CPOR {item.counts?.cpor_claim ?? 0} lines · sell-through {item.counts?.cst_staging ?? 0}{' '}
                  lines · jobs{' '}
                  {(item.affected_job_ids ?? []).join(', ') || '—'}
                </Typography>
              </Box>
            ))}
            {unmatchedPreview.length > 0 ? (
              <Alert severity="info">
                Unmatched (skipped on apply): {unmatchedPreview.map((i) => i.token).join(', ')}
              </Alert>
            ) : null}
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setPreviewOpen(false)}>Cancel</Button>
          <Button
            variant="contained"
            color="primary"
            disabled={!matchedPreview.length || applyMut.isPending}
            onClick={() => applyMut.mutate(applyPayload())}
            data-testid="pmg-confirm-resolve"
          >
            Confirm resolve
          </Button>
        </DialogActions>
      </Dialog>

      <Dialog open={jobList != null} onClose={() => setJobList(null)} maxWidth="xs" fullWidth>
        <DialogTitle>Jobs for this gap</DialogTitle>
        <DialogContent dividers>
          <Stack spacing={1}>
            <Typography variant="body2" color="text.secondary">
              Newest applicable job first. Each link opens that job in the existing steward.
            </Typography>
            {(jobList?.ids ?? []).map((id) => (
              <Button
                key={id}
                size="small"
                component={Link}
                href={jobList?.hrefFor(id) ?? '#'}
                variant="text"
                onClick={() => setJobList(null)}
              >
                Job {id}
              </Button>
            ))}
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setJobList(null)}>Close</Button>
        </DialogActions>
      </Dialog>
    </Stack>
  );
}
