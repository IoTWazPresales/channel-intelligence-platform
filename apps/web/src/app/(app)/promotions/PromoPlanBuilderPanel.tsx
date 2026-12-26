'use client';

import {
  Alert,
  Box,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  IconButton,
  MenuItem,
  Popover,
  Stack,
  TextField,
  Typography,
} from '@mui/material';
import InfoOutlinedIcon from '@mui/icons-material/InfoOutlined';
import RestartAltIcon from '@mui/icons-material/RestartAlt';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type { CellValueChangedEvent, ColDef, ICellRendererParams } from 'ag-grid-community';
import { useCallback, useMemo, useState } from 'react';

import { EnterpriseDataGrid } from '@/components/EnterpriseDataGrid';
import { EntitySearchAutocomplete } from '@/features/commercial-planner/EntitySearchAutocomplete';
import { invalidateAfterCaseWrite } from '@/features/promotions-funding/calendarClashKeys';
import { fmtMoney } from '@/features/promotions-funding/format';
import { LineSuggestion, priceHint, quantityHint } from '@/features/promotions-funding/LineSuggestion';
import {
  quarterOf,
  missingSkuItems,
  reservationText,
  type ReservationCoverage,
  type ReservationStatus,
} from '@/features/promotions-funding/reservation';
import { SkuGapsLink } from '@/features/promotions-funding/SkuGapsLink';
import { UsedPromotionTypes } from '@/features/promotions-funding/UsedPromotionTypes';
import { useLineIdentifierPreference } from '@/features/tenant/useLineIdentifierPreference';
import { TenantConfigNotice, userFacingError } from '@/features/workbench-ui/TenantConfigNotice';
import { apiGet, apiPost } from '@/lib/api';

import {
  hydratePlannerRows,
  markDirty,
  mergePromoPlanSuggestions,
  resetField,
  toCreateLines,
  toRecomputeSpecs,
  type DirtyField,
  type PlannerRow,
  type PromotionEvidence,
  type SuggestionLine,
} from './promoPlanDraftMerge';

function sellthroughCaption(evidence?: PromotionEvidence | null): string {
  if (evidence?.read_failed) return 'Sell-through evidence unavailable';
  const cover = evidence?.observed_cover;
  if (cover?.weeks == null) return 'Customer cover: Not available yet';
  return `Customer cover ${cover.weeks}w${cover.flag === 'high_cover' ? ' (high)' : ''}`;
}

/** The suggestion beside a cell. It opens the evidence. */
function SuggestionCell({ row, kind, onOpen }: { row?: PlannerRow; kind: 'price' | 'quantity'; onOpen: (key: string) => void }) {
  if (!row?.intelligence) return null;
  const text = kind === 'price' ? priceHint(row.intelligence) : quantityHint(row.intelligence);
  return (
    <Button
      size="small"
      variant="text"
      onClick={() => onOpen(row.row_key)}
      data-testid={`b4-${kind}-hint-${row.product_id}`}
      title={text}
      sx={{ justifyContent: 'flex-start', textAlign: 'left', whiteSpace: 'nowrap', overflow: 'hidden', maxWidth: '100%', px: 0.5 }}
    >
      {text}
    </Button>
  );
}

type DraftPayload = {
  window_start?: string | null;
  window_end?: string | null;
  window_assumed?: boolean;
  promotion_type?: string | null;
  promotion_type_assumed?: boolean;
  lines?: SuggestionLine[];
  suggested_estimate_qty?: number | null;
  budget_check?: {
    over_budget_warn?: boolean;
    create_blocked?: boolean;
    planned_from_lineup_derived?: boolean;
    reservation_source?: string;
    drawn_source?: string;
    reservation_status?: ReservationStatus;
    reservation_coverage?: ReservationCoverage | null;
    period_label?: string | null;
    tracks?: {
      money?: { status?: string; planned_reservation_usd?: number | null; drawn_cpor_usd?: number };
    };
  };
};

function MacExplainCell(params: ICellRendererParams<PlannerRow>) {
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  const row = params.data;
  if (!row) return null;
  const intake = row.intake_weighted || {};
  return (
    <Stack direction="row" spacing={0.5} alignItems="center" justifyContent="center" sx={{ width: '100%' }}>
      <IconButton
        size="small"
        data-testid={`b4-mac-popover-${row.product_id}`}
        aria-label="Cost evidence"
        onClick={(e) => {
          e.stopPropagation();
          e.preventDefault();
          setAnchor(e.currentTarget);
        }}
        onMouseDown={(e) => e.stopPropagation()}
      >
        <InfoOutlinedIcon fontSize="small" />
      </IconButton>
      <Popover open={Boolean(anchor)} anchorEl={anchor} onClose={() => setAnchor(null)}>
        <Box sx={{ p: 2, maxWidth: 420 }} data-testid={`b4-mac-popover-body-${row.product_id}`}>
          <Typography variant="subtitle2" gutterBottom>
            Cost from this customer’s sell-through
          </Typography>
          <Typography variant="body2">
            Cost: {String(intake.cost_basis ?? row.suggested_cost_basis ?? 'Not available yet')}
          </Typography>
          <Typography variant="body2">
            Field: {String(intake.evidence?.field_used ?? '—')} · reported week: {String(intake.evidence?.as_of ?? '—')}
          </Typography>
          <Typography variant="body2" sx={{ mt: 1 }}>
            Rule: {String(intake.blend?.formula ?? '—')}
          </Typography>
          <Typography variant="caption" color="text.secondary">
            Flags: {(intake.flags || row.flags || []).join(', ') || 'none'}
          </Typography>
        </Box>
      </Popover>
    </Stack>
  );
}

type CustomerPick = { id: number; customer_code: string; customer_name: string };

type TenantVocab = {
  cpor_channels?: string[];
  cpor_promotion_types?: string[];
};

export function PromoPlanBuilderPanel() {
  const qc = useQueryClient();
  const lineId = useLineIdentifierPreference();
  const [customer, setCustomer] = useState<CustomerPick | null>(null);
  const [channelPicked, setChannelPicked] = useState<string | null>(null);
  const [typePicked, setTypePicked] = useState<string | null>(null);
  const vocabQuery = useQuery({
    queryKey: ['auth', 'tenant-commercial-profile'],
    queryFn: ({ signal }) => apiGet<TenantVocab>('/api/v1/auth/tenant-commercial-profile', { signal }),
  });
  const channelOptions = vocabQuery.data?.cpor_channels ?? [];
  const typeOptions = vocabQuery.data?.cpor_promotion_types ?? [];
  const channel =
    channelPicked != null && channelOptions.includes(channelPicked)
      ? channelPicked
      : channelOptions.length === 1
        ? channelOptions[0]
        : '';
  const promotionType =
    typePicked != null && typeOptions.includes(typePicked)
      ? typePicked
      : typeOptions.length === 1
        ? typeOptions[0]
        : '';
  const channelMissing = vocabQuery.isSuccess && Array.isArray(vocabQuery.data?.cpor_channels) && channelOptions.length === 0;
  const typeMissing =
    vocabQuery.isSuccess && Array.isArray(vocabQuery.data?.cpor_promotion_types) && typeOptions.length === 0;
  const [seedCaseId, setSeedCaseId] = useState('');
  const [periodLabel, setPeriodLabel] = useState(() => quarterOf(new Date().toISOString()));
  const [windowStart, setWindowStart] = useState('');
  const [windowEnd, setWindowEnd] = useState('');
  const [basis, setBasis] = useState<DraftPayload | null>(null);
  const [openRow, setOpenRow] = useState<string | null>(null);
  const [draftError, setDraftError] = useState<string | null>(null);
  const [addProductId, setAddProductId] = useState('');
  const [addDistributorId, setAddDistributorId] = useState('');
  const [rows, setRows] = useState<PlannerRow[]>([]);
  const [budgetCheck, setBudgetCheck] = useState<DraftPayload['budget_check']>();
  const [productSetSource, setProductSetSource] = useState<string | null>(null);
  const [createMsg, setCreateMsg] = useState<string | null>(null);
  const [createIsError, setCreateIsError] = useState(false);
  const [draftLoading, setDraftLoading] = useState(false);

  const applyDraft = useCallback((payload: DraftPayload, mode: 'replace' | 'merge') => {
    const incoming = payload.lines ?? [];
    setBudgetCheck(payload.budget_check);
    setBasis(payload);
    setProductSetSource((payload as { product_set_source?: string | null }).product_set_source ?? null);
    setRows((prev) => {
      const next = mode === 'merge' ? mergePromoPlanSuggestions(prev, incoming) : hydratePlannerRows(incoming);
      const evidence = new Map(incoming.map((line) => [line.row_key, line.promotion_evidence]));
      return next.map((row) => ({ ...row, evidence_caption: sellthroughCaption(evidence.get(row.row_key)) }));
    });
  }, []);

  const seedKeepsOwn = /^\d+$/.test(seedCaseId.trim());
  const canCompose = Boolean(customer?.id) || seedKeepsOwn;
  const choiceMissing =
    !seedKeepsOwn &&
    ((channelOptions.length > 1 && channel === '') || (typeOptions.length > 1 && promotionType === ''));

  const windowHalf = Boolean(windowStart) !== Boolean(windowEnd);
  const windowBad = windowHalf || (Boolean(windowStart) && windowEnd < windowStart);

  const loadDraft = useCallback(
    async (mode: 'replace' | 'merge', extra?: PlannerRow[]) => {
      if (!canCompose) return;
      setDraftLoading(true);
      setDraftError(null);
      try {
        const working = extra ?? rows;
        const period = periodLabel.trim() || null;
        let payload: DraftPayload;
        const body: Record<string, unknown> = {
          period_label: period,
        };
        if (windowStart && windowEnd) {
          body.window_start = windowStart;
          body.window_end = windowEnd;
        }
        if (promotionType && !seedKeepsOwn) body.promotion_type = promotionType;
        if (/^\d+$/.test(seedCaseId)) body.seed_case_id = Number(seedCaseId);
        if (customer?.id) body.customer_id = customer.id;
        if (mode === 'merge' || (extra && extra.length)) {
          payload = await apiPost<DraftPayload>('/api/v1/cpor/intelligence/promo-plan-draft/recompute', {
            ...body,
            lines: toRecomputeSpecs(working),
          });
        } else {
          const sp = new URLSearchParams();
          if (typeof body.seed_case_id === 'number') sp.set('seed_case_id', String(body.seed_case_id));
          if (typeof body.customer_id === 'number') sp.set('customer_id', String(body.customer_id));
          if (period) sp.set('period_label', period);
          for (const key of ['window_start', 'window_end', 'promotion_type']) {
            if (body[key]) sp.set(key, String(body[key]));
          }
          payload = await apiGet<DraftPayload>(`/api/v1/cpor/intelligence/promo-plan-draft?${sp.toString()}`);
        }
        applyDraft(payload, mode);
      } catch (err) {
        setDraftError(userFacingError(err));
      } finally {
        setDraftLoading(false);
      }
    },
    [applyDraft, canCompose, customer, periodLabel, promotionType, rows, seedCaseId, seedKeepsOwn, windowEnd, windowStart],
  );

  const createFromDraft = useMutation({
    mutationFn: () =>
      apiPost<Record<string, unknown>>('/api/v1/cpor/intelligence/promo-plan-draft/create-case', {
        ...( /^\d+$/.test(seedCaseId) ? { seed_case_id: Number(seedCaseId) } : {}),
        ...(customer?.id ? { customer_id: customer.id } : {}),
        ...(channel ? { channel } : {}),
        ...(promotionType ? { promotion_type: promotionType } : {}),
        period_label: periodLabel.trim() || null,
        ...(windowStart && windowEnd ? { window_start: windowStart, window_end: windowEnd } : {}),
        confirm_over_budget: true,
        lines: toCreateLines(rows),
      }),
    onSuccess: (res) => {
      // A new draft case: refresh the case lists, the exact counts and the clash summary.
      void invalidateAfterCaseWrite(qc);
      setCreateIsError(false);
      setCreateMsg(
        `Created draft case #${String(res.case_id)} (${String(res.case_code)}) · ${String((res.line_ids as number[] | undefined)?.length ?? 1)} line(s) · budget ${String(res.budget_status)}${res.over_budget_warn ? ' (over-budget warn)' : ''}`,
      );
    },
    onError: (err) => {
      setCreateIsError(true);
      setCreateMsg(userFacingError(err));
    },
  });

  const onCellValueChanged = useCallback((e: CellValueChangedEvent<PlannerRow>) => {
    const field = e.colDef.field as DirtyField | undefined;
    if (!field || e.data == null || e.oldValue === e.newValue) return;
    if (!['estimate_qty', 'cost_basis', 'srp', 'cover_weeks', 'distributor_id', 'pod_quarter'].includes(field)) {
      return;
    }
    setRows((prev) =>
      prev.map((row) => (row.row_key === e.data?.row_key ? markDirty(row, field, e.newValue as never) : row)),
    );
  }, []);

  const colDefs: ColDef<PlannerRow>[] = useMemo(
    () => [
      ...lineId.columns<PlannerRow>(
        { sku: 'product_sku', salesModel: 'product_sales_model_name' },
        { minWidth: 120, editable: false },
      ),
      { field: 'product_name', headerName: 'Product', minWidth: 160, editable: false, flex: 1 },
      {
        field: 'srp',
        headerName: 'SRP',
        minWidth: 110,
        editable: true,
        valueFormatter: (p) => (p.value == null ? 'Not available yet' : String(p.value)),
        cellClassRules: { 'cip-cell-dirty': (p) => Boolean(p.data?.dirty_fields.includes('srp')) },
      },
      {
        colId: 'price_hint',
        headerName: 'Suggested price',
        minWidth: 200,
        editable: false,
        sortable: false,
        filter: false,
        cellRenderer: (p: ICellRendererParams<PlannerRow>) => (
          <SuggestionCell row={p.data} kind="price" onOpen={setOpenRow} />
        ),
      },
      {
        field: 'estimate_qty',
        headerName: 'Units',
        minWidth: 110,
        editable: true,
        valueFormatter: (p) => (
          p.data?.flags.includes('cip_qty_unavailable') && !p.data.dirty_fields.includes('estimate_qty')
            ? 'Not available yet'
            : String(p.value ?? 'Not available yet')
        ),
        cellClassRules: { 'cip-cell-dirty': (p) => Boolean(p.data?.dirty_fields.includes('estimate_qty')) },
      },
      {
        colId: 'quantity_hint',
        headerName: 'Suggested quantity',
        minWidth: 220,
        editable: false,
        sortable: false,
        filter: false,
        cellRenderer: (p: ICellRendererParams<PlannerRow>) => (
          <SuggestionCell row={p.data} kind="quantity" onOpen={setOpenRow} />
        ),
      },
      {
        field: 'distributor_id',
        headerName: 'Distributor',
        minWidth: 110,
        editable: true,
        cellClassRules: { 'cip-cell-dirty': (p) => Boolean(p.data?.dirty_fields.includes('distributor_id')) },
      },
      {
        field: 'pod_quarter',
        headerName: 'POD qtr',
        minWidth: 100,
        editable: true,
        cellClassRules: { 'cip-cell-dirty': (p) => Boolean(p.data?.dirty_fields.includes('pod_quarter')) },
      },
      {
        field: 'cost_basis',
        headerName: 'MAC',
        minWidth: 110,
        editable: true,
        cellClassRules: { 'cip-cell-dirty': (p) => Boolean(p.data?.dirty_fields.includes('cost_basis')) },
        valueFormatter: (p) => (p.value == null || p.value === '' ? 'Not available yet' : String(p.value)),
      },
      {
        colId: 'mac_explain',
        headerName: 'Cost evidence',
        minWidth: 88,
        maxWidth: 100,
        editable: false,
        sortable: false,
        filter: false,
        cellRenderer: MacExplainCell,
      },
      {
        field: 'cover_weeks',
        headerName: 'Cover wks',
        minWidth: 110,
        editable: true,
        cellClassRules: { 'cip-cell-dirty': (p) => Boolean(p.data?.dirty_fields.includes('cover_weeks')) },
      },
      { field: 'cover_source', headerName: 'Cover src', minWidth: 120, editable: false },
      {
        field: 'evidence_caption',
        headerName: 'Evidence',
        minWidth: 320,
        editable: false,
        tooltipValueGetter: (p) => (p.value == null || p.value === '' ? '' : String(p.value)),
      },
      {
        headerName: 'Reset',
        colId: 'reset',
        minWidth: 72,
        maxWidth: 72,
        pinned: 'right',
        sortable: false,
        filter: false,
        cellRenderer: (params: ICellRendererParams<PlannerRow>) => {
          const row = params.data;
          if (!row) return null;
          return (
            <IconButton
              size="small"
              data-testid={`b4-reset-row-${row.product_id}`}
              aria-label="Reset to suggested"
              disabled={row.dirty_fields.length === 0}
              onClick={() => {
                setRows((prev) =>
                  prev.map((r) => {
                    if (r.row_key !== row.row_key) return r;
                    return row.dirty_fields.reduce((acc, field) => resetField(acc, field), r);
                  }),
                );
              }}
            >
              <RestartAltIcon fontSize="small" />
            </IconButton>
          );
        },
      },
    ],
    [lineId],
  );

  const shown = rows.find((row) => row.row_key === openRow) ?? null;

  return (
    <Box
      data-testid="promo-plan-builder-b4"
      sx={{
        '& .cip-cell-dirty': { backgroundColor: 'warning.light' },
      }}
    >
      <Typography variant="subtitle1" sx={{ mb: 1 }}>
        Create promotion plan
      </Typography>
      <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>
        Pick a customer, a period and the promotion dates. Lines are the products that customer’s own
        sell-through reports. SRP is the price they report now. The suggested price and quantity come from
        their sell-through, past promotions and shelf prices: press one to see its evidence. Flags do not block.
      </Typography>
      {channelMissing || typeMissing ? (
        <TenantConfigNotice
          codes={[
            ...(channelMissing ? ['channel_not_configured'] : []),
            ...(typeMissing ? ['promotion_type_not_configured'] : []),
          ]}
        />
      ) : null}
      <UsedPromotionTypes />
      {seedKeepsOwn ? (
        <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }} data-testid="b4-seed-keeps-channel">
          A seed case keeps its own channel and type.
        </Typography>
      ) : null}
      <Stack direction="row" spacing={1} alignItems="center" sx={{ mb: 1 }} flexWrap="wrap" useFlexGap>
        <Box sx={{ minWidth: 280, flex: 1 }}>
          <EntitySearchAutocomplete<CustomerPick>
            label="Customer"
            value={customer}
            onChange={setCustomer}
            getOptionLabel={(o) => `${o.customer_code} — ${o.customer_name}`}
            fetchOptions={async (query, signal) => {
              const needle = query.trim();
              const res = await apiGet<{ items: CustomerPick[] }>(
                `/api/v1/customers?page=1&page_size=25${needle ? `&q=${encodeURIComponent(needle)}` : ''}`,
                { signal },
              );
              return res.items ?? [];
            }}
          />
        </Box>
        <TextField
          size="small"
          label="Period"
          value={periodLabel}
          onChange={(e) => setPeriodLabel(e.target.value)}
          inputProps={{ 'data-testid': 'b4-period-label' }}
          sx={{ width: 140 }}
        />
        <TextField
          size="small"
          type="date"
          label="Starts"
          value={windowStart}
          onChange={(e) => setWindowStart(e.target.value)}
          InputLabelProps={{ shrink: true }}
          inputProps={{ 'data-testid': 'b4-window-start' }}
          sx={{ width: 160 }}
        />
        <TextField
          size="small"
          type="date"
          label="Ends"
          value={windowEnd}
          onChange={(e) => setWindowEnd(e.target.value)}
          error={windowBad}
          InputLabelProps={{ shrink: true }}
          inputProps={{ 'data-testid': 'b4-window-end' }}
          sx={{ width: 160 }}
        />
        <TextField
          size="small"
          label="Seed case id (optional)"
          value={seedCaseId}
          onChange={(e) => setSeedCaseId(e.target.value)}
          inputProps={{ 'data-testid': 'b4-seed-case-id' }}
          sx={{ width: 180 }}
        />
        <TextField
          select
          size="small"
          label="Channel"
          value={channel}
          onChange={(e) => setChannelPicked(e.target.value)}
          disabled={channelOptions.length === 0}
          sx={{ width: 180 }}
          inputProps={{ 'data-testid': 'b4-channel' }}
        >
          {channel === '' ? <MenuItem value="">Choose a channel</MenuItem> : null}
          {channelOptions.map((name) => (
            <MenuItem key={name} value={name}>
              {name}
            </MenuItem>
          ))}
        </TextField>
        <TextField
          select
          size="small"
          label="Promotion type"
          value={promotionType}
          onChange={(e) => setTypePicked(e.target.value)}
          disabled={typeOptions.length === 0}
          sx={{ width: 200 }}
          inputProps={{ 'data-testid': 'b4-promotion-type' }}
        >
          {promotionType === '' ? <MenuItem value="">Choose a promotion type</MenuItem> : null}
          {typeOptions.map((name) => (
            <MenuItem key={name} value={name}>
              {name}
            </MenuItem>
          ))}
        </TextField>
        <Button
          size="small"
          data-testid="b4-build-draft"
          onClick={() => void loadDraft('replace')}
          disabled={!canCompose || draftLoading || !periodLabel.trim() || windowBad}
        >
          {draftLoading ? 'Building…' : 'Propose from evidence'}
        </Button>
        <Button
          size="small"
          data-testid="b4-refresh-suggestions"
          onClick={() => void loadDraft('merge')}
          disabled={rows.length === 0 || draftLoading || windowBad}
        >
          Refresh suggestions
        </Button>
        <Button
          size="small"
          variant="contained"
          data-testid="b4-create-case"
          disabled={rows.length === 0 || createFromDraft.isPending || !canCompose || choiceMissing || windowBad}
          onClick={() => {
            const over = Boolean(budgetCheck?.over_budget_warn);
            if (
              over &&
              !window.confirm(
                'Budget check is over reserved support. Create draft case anyway? (hard enforce may still block server-side)',
              )
            ) {
              return;
            }
            setCreateMsg(null);
            void createFromDraft.mutate();
          }}
        >
          {createFromDraft.isPending ? 'Creating…' : 'Create draft CPOR case'}
        </Button>
        <Button size="small" href="/commercial-planner/cpor-cases">
          Open Case book
        </Button>
      </Stack>
      <Stack direction="row" spacing={1} alignItems="center" sx={{ mb: 1 }} flexWrap="wrap" useFlexGap>
        <TextField
          size="small"
          label="Add product id"
          value={addProductId}
          onChange={(e) => setAddProductId(e.target.value)}
          inputProps={{ 'data-testid': 'b4-add-product-id' }}
          sx={{ width: 140 }}
        />
        <TextField
          size="small"
          label="Distributor id"
          value={addDistributorId}
          onChange={(e) => setAddDistributorId(e.target.value)}
          inputProps={{ 'data-testid': 'b4-add-distributor-id' }}
          sx={{ width: 140 }}
        />
        <Button
          size="small"
          data-testid="b4-add-line"
          disabled={!/^\d+$/.test(addProductId) || !/^\d+$/.test(seedCaseId)}
          onClick={() => {
            const pid = Number(addProductId);
            const did = /^\d+$/.test(addDistributorId) ? Number(addDistributorId) : null;
            const extra: PlannerRow = {
              row_key: `${pid}:${did ?? ''}:${periodLabel}:new`,
              seed_line_id: null,
              product_id: pid,
              product_sku: null,
              product_sales_model_name: null,
              product_name: null,
              distributor_id: did,
              customer_id: null,
              pod_quarter: periodLabel,
              srp: null,
              estimate_qty: 0,
              cost_basis: null,
              cover_weeks: null,
              cover_source: 'tenant_default',
              cover_override: null,
              suggested_srp: null,
              suggested_estimate_qty: 0,
              suggested_cost_basis: null,
              suggested_distributor_id: did,
              suggested_pod_quarter: periodLabel,
              suggested_cover_weeks: null,
              dirty_fields: [],
              intake_weighted: {},
              flags: [],
              evidence_caption: sellthroughCaption(undefined),
            };
            const next = [...rows, extra];
            setRows(next);
            setAddProductId('');
            void loadDraft('merge', next);
          }}
        >
          Add line
        </Button>
      </Stack>
      {windowBad ? (
        <Typography variant="caption" color="error" component="div" sx={{ mb: 1 }}>
          {windowHalf ? 'Give both a start and an end date, or neither.' : 'The end date is before the start date.'}
        </Typography>
      ) : null}
      {draftError ? (
        <Alert severity="error" sx={{ mb: 1 }} data-testid="b4-draft-error">
          The suggestions could not be loaded. {draftError}
        </Alert>
      ) : null}
      {createMsg ? (
        <Alert
          severity={createIsError ? 'warning' : 'success'}
          sx={{ mb: 1 }}
          onClose={() => setCreateMsg(null)}
          data-testid="b4-create-result"
        >
          {createMsg}
        </Alert>
      ) : null}
      {budgetCheck?.over_budget_warn ? (
        <Alert severity="warning" sx={{ mb: 1 }} data-testid="b4-over-budget-warn">
          Over-budget vs entered planned support (warn only unless hard enforce blocks create).
        </Alert>
      ) : null}
      {rows.length > 0 ? (
        <>
          <Typography variant="body2" component="div" data-testid="b4-draft-summary" sx={{ mb: 1 }}>
            Lines: {rows.length} · source: {productSetSource ?? '—'} · budget status{' '}
            {String(budgetCheck?.tracks?.money?.status ?? '—')} · planned reservation USD{' '}
            {budgetCheck?.tracks?.money?.planned_reservation_usd == null
              ? 'Not available yet'
              : fmtMoney(budgetCheck.tracks.money.planned_reservation_usd)}{' '}
            ·{' '}
            {budgetCheck?.drawn_source === 'budget_ledger' ? 'ledger drawn' : 'drawn'} USD{' '}
            {fmtMoney(budgetCheck?.tracks?.money?.drawn_cpor_usd)} · typed cells survive Refresh
          </Typography>
          {budgetCheck?.reservation_status ? (
            <Typography variant="caption" color="text.secondary" component="div" data-testid="b4-reservation" sx={{ mb: 1 }}>
              {reservationText(
                budgetCheck.reservation_status,
                budgetCheck.reservation_coverage,
                budgetCheck.period_label ?? periodLabel,
              )}{' '}
              <SkuGapsLink
                items={missingSkuItems(budgetCheck.reservation_coverage)}
                period={budgetCheck.period_label ?? periodLabel}
              />
            </Typography>
          ) : null}
          {basis?.window_start && basis.window_end ? (
            <Typography variant="caption" color="text.secondary" component="div" data-testid="b4-suggestion-basis" sx={{ mb: 1 }}>
              Suggested for {basis.promotion_type}
              {basis.promotion_type_assumed ? ' (assumed, no type chosen)' : ''}, {basis.window_start} to {basis.window_end}
              {basis.window_assumed ? '. No dates given, so the whole quarter is used.' : '.'} Press Refresh suggestions
              after a change.
            </Typography>
          ) : null}
          <EnterpriseDataGrid
            rowData={rows}
            columnDefs={colDefs}
            height={420}
            gridOptions={{
              getRowId: (p) => p.data.row_key,
              singleClickEdit: true,
              onCellValueChanged,
              stopEditingWhenCellsLoseFocus: true,
            }}
          />
          <Typography variant="caption" color="text.secondary" sx={{ mt: 1, display: 'block' }}>
            Cover weeks here is a session override only — it does not write customer cover policy. Reset restores
            suggested values. The cost evidence is explain-only.
          </Typography>
        </>
      ) : (
        <Typography variant="caption" color="text.secondary">
          Pick a customer and period, then propose from evidence. The customer’s own sell-through is the
          product set. Optional seed case id still works. Edits stick
          across Refresh; Reset restores the suggestion.
        </Typography>
      )}
      <Dialog open={shown != null} onClose={() => setOpenRow(null)} maxWidth="sm" fullWidth>
        {shown?.intelligence ? (
          <>
            <DialogTitle>{shown.product_name ?? shown.product_sku ?? `Product ${shown.product_id}`}</DialogTitle>
            <DialogContent>
              <LineSuggestion intel={shown.intelligence} currency={shown.intelligence.price.currency} />
            </DialogContent>
            <DialogActions>
              <Button onClick={() => setOpenRow(null)}>Close</Button>
              <Button
                variant="contained"
                disabled={shown.intelligence.price.suggested == null}
                data-testid="b4-use-price"
                onClick={() => {
                  const value = shown.intelligence?.price.suggested;
                  setRows((prev) => prev.map((r) => (r.row_key === shown.row_key ? markDirty(r, 'srp', value) : r)));
                  setOpenRow(null);
                }}
              >
                Use this price
              </Button>
            </DialogActions>
          </>
        ) : null}
      </Dialog>
    </Box>
  );
}
