'use client';

import CheckCircleOutlineIcon from '@mui/icons-material/CheckCircleOutline';
import FileDownloadOutlinedIcon from '@mui/icons-material/FileDownloadOutlined';
import type { CellClickedEvent, CellValueChangedEvent, ColDef } from 'ag-grid-community';
import {
  Alert,
  Box,
  Button,
  Card,
  CardActionArea,
  CardContent,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Snackbar,
  Stack,
  TextField,
  Tooltip,
  Typography,
  useMediaQuery,
} from '@mui/material';
import { alpha, useTheme } from '@mui/material/styles';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import NextLink from 'next/link';
import { useRouter } from 'next/navigation';
import { useMemo, useState } from 'react';

import { CporComparableCasesPanel } from '@/app/(app)/commercial-planner/cpor-cases/[id]/CporComparableCasesPanel';
import { EnterpriseDataGrid } from '@/components/EnterpriseDataGrid';
import { EntitySearchAutocomplete } from '@/features/commercial-planner/EntitySearchAutocomplete';
import { DualMoney } from '@/features/cpor/DualMoney';
import { CaseCustomersPanel, VoidedLinesPanel, VoidLineDialog } from '@/features/promotions-funding/CaseLineExtras';
import { CaseMarginPanel } from '@/features/promotions-funding/CaseMarginPanel';
import { PLANNER_CAPABILITIES } from '@/features/promotions-funding/capabilities';
import { fmtCompact, fmtInt, fmtMoney, fmtPct } from '@/features/promotions-funding/format';
import { notConfiguredCodes, TenantConfigNotice, userFacingError } from '@/features/workbench-ui/TenantConfigNotice';
import {
  ACTION_LABELS,
  estimateQtyFromLines,
  LIFECYCLE_STAGES,
  ORIGIN_LABEL,
  STAGE_LABEL,
  stageTone,
  supportFromLines,
  type PlanStage,
} from '@/features/promotions-funding/lifecycle';
import {
  budgetPositionKey,
  budgetPositionUrl,
  budgetUse,
  quarterOf,
  type BudgetPosition,
} from '@/features/promotions-funding/reservation';
import { SkuGapsLink } from '@/features/promotions-funding/SkuGapsLink';
import type { CporCaseDetail, CporCaseLine } from '@/features/promotions-funding/types';
import {
  invalidateAfterCaseWrite,
  invalidateClashSummary,
} from '@/features/promotions-funding/calendarClashKeys';
import { apiDownloadBlob, apiGet, apiPatch, apiPost } from '@/lib/api';
import { LineSuggestion, type LineIntelligence } from '@/features/promotions-funding/LineSuggestion';
import { CapabilityLedger } from '@/features/workbench-ui/CapabilityLedger';
import { EntityContextPanel, KeyValueList } from '@/features/workbench-ui/EntityContextPanel';
import { HeadlineFigure, HeadlineStrip } from '@/features/workbench-ui/HeadlineFigure';
import { LifecycleRail } from '@/features/workbench-ui/LifecycleRail';
import { Panel, PanelRow } from '@/features/workbench-ui/Panel';
import { StatusChip } from '@/features/workbench-ui/controls';
import { COST_MISSING, lineSupport, lineSupportNote, lineSupportText, NO_SUPPORT_DUE } from '@/features/promotions-funding/noSupportDue';
import { NotedAmount } from '@/features/promotions-funding/NotedAmount';

/** The imported file had no value here. The stored 0 is not a price or a margin. */
function notInFile(line: CporCaseLine | undefined, field: string): string | null {
  return line?.not_in_file?.includes(field) ? 'Not in file' : null;
}

type ProductPick = { id: number; sku: string; name: string };

type CipQtyLine = {
  line_id: number | null;
  suggested_estimate_qty?: number | null;
  intelligence?: LineIntelligence | null;
  flags?: string[];
  blocks?: boolean;
};

type MappingProfile = { profile_code: string; display_name: string; is_default: boolean };

const EDITABLE = new Set(['draft', 'rejected']);

const ACTION_TARGET: Record<string, string> = {
  propose: 'proposed',
  approve: 'approved',
  reject: 'rejected',
  resend: 'proposed',
  activate: 'active',
  end: 'ended',
  settle: 'settled',
  cancel: 'cancelled',
};

function fxBasisText(data: {
  roe_snapshot?: number | null;
  fx_booked_source?: string | null;
  fx_booked_rate_date?: string | null;
  fx_override_reason?: string | null;
}): string {
  const rate = data.roe_snapshot != null ? data.roe_snapshot.toFixed(2) : '—';
  if (data.fx_booked_source === 'manual_override') {
    return `Rate ${rate} is a manual override${data.fx_override_reason ? `: ${data.fx_override_reason}` : ''}`;
  }
  if (data.fx_booked_source === 'stored') {
    return `Rate ${rate} is the stored daily rate${data.fx_booked_rate_date ? ` for ${data.fx_booked_rate_date}` : ''}`;
  }
  return `Rate ${rate} was carried over with the case`;
}

export function PlanWorkspace({ caseId, onBack }: { caseId: number; onBack: () => void }) {
  const theme = useTheme();
  const isMobile = useMediaQuery(theme.breakpoints.down('md'));
  const router = useRouter();
  const qc = useQueryClient();
  const [selectedLine, setSelectedLine] = useState<number | null>(null);
  const [voidLine, setVoidLine] = useState<CporCaseLine | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  const [rejectOpen, setRejectOpen] = useState(false);
  const [rejectComment, setRejectComment] = useState('');
  const [endOpen, setEndOpen] = useState(false);
  const [endReason, setEndReason] = useState('');
  const [exportOpen, setExportOpen] = useState(false);
  const [addOpen, setAddOpen] = useState(false);
  const [product, setProduct] = useState<ProductPick | null>(null);
  const [srp, setSrp] = useState('13999');
  const [estimate, setEstimate] = useState('20');
  const [approveOpen, setApproveOpen] = useState(false);
  const [approveRate, setApproveRate] = useState('');
  const [approveReason, setApproveReason] = useState('');
  const [proposedEdit, setProposedEdit] = useState('');

  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: ['cpor', 'case', caseId],
    queryFn: ({ signal }) => apiGet<CporCaseDetail>(`/api/v1/cpor/cases/${caseId}`, { signal }),
    enabled: caseId > 0,
  });

  // The line-up's reservation for the quarter this plan starts in, the same read as the planner's cards.
  const budgetPeriod = data?.window_start ? quarterOf(data.window_start) : null;
  const budget = useQuery({
    queryKey: budgetPositionKey(budgetPeriod ?? ''),
    queryFn: ({ signal }) => apiGet<BudgetPosition>(budgetPositionUrl(budgetPeriod!), { signal }),
    enabled: budgetPeriod != null,
  });

  const editable = !!data && EDITABLE.has(data.status);
  const ccy = (data?.currency_code ?? '').trim() || null;
  const lines = data?.lines ?? [];
  const shared = (data?.customers?.length ?? 0) > 1;
  const line = lines.find((l) => l.id === selectedLine) ?? null;
  const support = data ? (data.ttl_support_zar ?? supportFromLines(lines)) : 0;
  const unknownLines = lines.filter((l) => l.cost_missing && lineSupport(l) == null).length;
  const units = estimateQtyFromLines(lines);
  const flagCount = lines.reduce((n, l) => n + (l.flags?.length ?? 0), 0);
  const budgetRead = budgetUse(budget.data, budgetPeriod ?? '');
  const budgetText = budget.isError
    ? 'The reservation could not be loaded.'
    : budget.isLoading
      ? 'Loading…'
      : budgetPeriod == null
        ? 'This plan has no start date.'
        : budgetRead.text;
  const budgetPct = budgetRead.pct;
  const overBudget = budgetPct != null && budgetPct > 100;

  const patchLine = useMutation({
    mutationFn: (payload: { lineId: number; body: Record<string, number> }) =>
      apiPatch(`/api/v1/cpor/cases/${caseId}/lines/${payload.lineId}`, payload.body),
    onSuccess: async () => {
      await qc.invalidateQueries({ queryKey: ['cpor', 'case', caseId] });
      await qc.invalidateQueries({ queryKey: ['cpor', 'cases'] });
    },
    onError: (e) => setToast(userFacingError(e)),
  });

  const transition = useMutation({
    mutationFn: (payload: {
      action: string;
      comment?: string;
      confirm_over_budget_reapproval?: boolean;
      fx_rate?: number | null;
      fx_rate_reason?: string;
    }) => apiPost(`/api/v1/cpor/cases/${caseId}/transition`, payload),
    onSuccess: async (_r, vars) => {
      setRejectOpen(false);
      setApproveOpen(false);
      setEndOpen(false);
      setEndReason('');
      setToast(`${data?.case_code ?? caseId} → ${ACTION_LABELS[vars.action] ?? vars.action}`);
      await qc.invalidateQueries({ queryKey: ['cpor', 'case', caseId] });
      await qc.invalidateQueries({ queryKey: ['cpor', 'cases'] });
      await invalidateClashSummary(qc);
      await refetch();
    },
    onError: (e) => setToast(userFacingError(e)),
  });

  // N-0044 (BACKLOG-202): FX mode and proposed rate were editable only in the retired
  // CporCaseWorkspace after create. Same PATCH, same draft/rejected rule as the line edits.
  const patchFx = useMutation({
    mutationFn: (body: { fx_mode?: 'booked' | 'floating'; fx_proposed_rate?: number }) =>
      apiPatch(`/api/v1/cpor/cases/${caseId}`, body),
    onSuccess: async () => {
      setProposedEdit('');
      await qc.invalidateQueries({ queryKey: ['cpor', 'case', caseId] });
    },
    onError: (e) => setToast(userFacingError(e)),
  });

  const addLine = useMutation({
    mutationFn: () =>
      apiPost(`/api/v1/cpor/cases/${caseId}/lines`, {
        product_id: product!.id,
        srp: Number(srp),
        estimate_qty: Number(estimate),
      }),
    onSuccess: async () => {
      setAddOpen(false);
      setProduct(null);
      await qc.invalidateQueries({ queryKey: ['cpor', 'case', caseId] });
      // A live line brings a case whose lines were all voided back into the clash summary.
      await invalidateAfterCaseWrite(qc);
      await refetch();
    },
    onError: (e) => setToast(userFacingError(e)),
  });

  const qtyPreview = useQuery({
    queryKey: ['cpor', 'cip-quantities', caseId],
    queryFn: ({ signal }) =>
      apiGet<{ lines?: CipQtyLine[]; blocks?: boolean; formula?: string }>(
        `/api/v1/cpor/cases/${caseId}/cip-quantities`,
        { signal },
      ),
    enabled: caseId > 0,
  });
  const qtyById = new Map(
    (qtyPreview.data?.lines ?? [])
      .filter((row): row is CipQtyLine & { line_id: number } => row.line_id != null)
      .map((row) => [row.line_id, row]),
  );

  const applyQty = useMutation({
    mutationFn: () =>
      apiPost<{ lines?: CipQtyLine[]; kept?: unknown[]; blocks?: boolean }>(`/api/v1/cpor/cases/${caseId}/cip-quantities`, {}),
    onSuccess: async (res) => {
      const n = res?.lines?.length ?? 0;
      const kept = res?.kept?.length ?? 0;
      setToast(
        `Filled ${n} line${n === 1 ? '' : 's'} with the suggested quantity.${
          kept ? ` ${kept} typed ${kept === 1 ? 'quantity was' : 'quantities were'} kept.` : ''
        }`,
      );
      await qc.invalidateQueries({ queryKey: ['cpor', 'case', caseId] });
      await qc.invalidateQueries({ queryKey: ['cpor', 'cip-quantities', caseId] });
      await refetch();
    },
    onError: (e) => setToast(userFacingError(e)),
  });

  const profilesQuery = useQuery({
    queryKey: ['cpor', 'historical', 'profiles'],
    queryFn: ({ signal }) =>
      apiGet<{ profiles?: MappingProfile[] }>('/api/v1/cpor/historical-import/profiles', { signal }),
    enabled: exportOpen,
  });
  const exportProfile =
    (profilesQuery.data?.profiles ?? []).find((profile) => profile.is_default) ??
    (profilesQuery.data?.profiles ?? [])[0];

  const exportCase = useMutation({
    mutationFn: async () => {
      const query = exportProfile
        ? `?profile_code=${encodeURIComponent(exportProfile.profile_code)}`
        : '';
      const created = await apiPost<{ export_version?: number; file_name?: string }>(
        `/api/v1/cpor/cases/${caseId}/export-profile${query}`,
        {},
      );
      const version = created?.export_version;
      if (version != null) {
        await apiDownloadBlob(
          `/api/v1/cpor/cases/${caseId}/exports/${version}/file`,
          created.file_name ?? `${data?.case_code ?? 'cpor'}-v${version}.xlsx`,
        );
      }
      return created;
    },
    onSuccess: () => setToast(`${data?.case_code ?? caseId} exported in the stored column layout.`),
    onError: (e) => setToast(userFacingError(e)),
  });

  const onCell = (e: CellValueChangedEvent<CporCaseLine>) => {
    if (!e.data || !e.colDef.field) return;
    const field = e.colDef.field;
    if (field !== 'srp' && field !== 'dealer_margin_pct' && field !== 'estimate_qty') return;
    const value = Number(e.newValue);
    if (!Number.isFinite(value)) return;
    patchLine.mutate({ lineId: e.data.id, body: { [field]: value } });
    setToast(`${e.data.product_sku ?? e.data.id}: waterfall recomputed on the server`);
  };

  const columnDefs = useMemo<ColDef<CporCaseLine>[]>(
    () => [
      {
        field: 'product_sku',
        headerName: 'Product',
        minWidth: 210,
        flex: 1.4,
        pinned: 'left',
        cellRenderer: (p: { data?: CporCaseLine }) =>
          p.data ? (
            <Box sx={{ lineHeight: 1.2 }}>
              <Typography variant="body2" noWrap>
                {p.data.product_name}
              </Typography>
              <Typography variant="caption" color="text.secondary">
                {p.data.product_sku} · layer {p.data.pod_quarter ?? '—'}
                {p.data.cancelled_in_file ? ' · cancelled in the file' : ''}
              </Typography>
            </Box>
          ) : null,
      },
      ...(shared ? [{ field: 'customer_name' as const, headerName: 'Customer', minWidth: 130, flex: 0.8 }] : []),
      {
        field: 'srp',
        headerName: 'Promo SRP',
        type: 'rightAligned',
        width: 115,
        editable,
        valueFormatter: (p) => notInFile(p.data, 'srp') ?? fmtMoney(p.value as number, ccy),
        cellClass: editable ? 'lab-editable' : undefined,
      },
      {
        field: 'dealer_margin_pct',
        headerName: 'Dealer %',
        type: 'rightAligned',
        width: 95,
        editable,
        valueFormatter: (p) => notInFile(p.data, 'dealer_margin_pct') ?? fmtPct(p.value as number),
        valueParser: (p) => {
          const n = Number(String(p.newValue).replace('%', ''));
          return n > 1 ? n / 100 : n;
        },
      },
      {
        field: 'dealer_price',
        headerName: 'Dealer price',
        type: 'rightAligned',
        width: 115,
        valueFormatter: (p) => fmtMoney(p.value as number | null, ccy),
      },
      {
        field: 'cost_basis',
        headerName: 'Cost basis',
        type: 'rightAligned',
        width: 115,
        valueFormatter: (p) => fmtMoney(p.value as number | null, ccy),
      },
      {
        field: 'support_unit',
        headerName: 'Support / unit',
        type: 'rightAligned',
        width: 120,
        valueFormatter: (p) => fmtMoney(p.value as number | null, ccy),
      },
      {
        field: 'estimate_qty',
        headerName: 'Est. units',
        type: 'rightAligned',
        width: 105,
        editable,
        valueFormatter: (p) => fmtInt(p.value as number),
        cellClass: editable ? 'lab-editable' : undefined,
      },
      {
        colId: 'ttl_support',
        headerName: 'Line support',
        type: 'rightAligned',
        width: 230,
        valueGetter: (p) => (p.data ? lineSupport(p.data) : null),
        valueFormatter: (p) => (p.data ? lineSupportText(p.data, ccy) : ''),
        cellRenderer: (p: { data?: CporCaseLine }) =>
          p.data ? (
            <NotedAmount
              amount={fmtCompact(p.data.no_support_due ? 0 : lineSupport(p.data), ccy)}
              note={lineSupportNote(p.data, ccy)}
            />
          ) : null,
      },
      {
        field: 'flags',
        headerName: 'Flags',
        minWidth: 220,
        flex: 1.4,
        valueFormatter: (p) => ((p.value as string[]) ?? []).join(' · '),
        cellStyle: (p) => (((p.value as string[]) ?? []).length ? { color: theme.palette.warning.main } : null),
      },
    ],
    [ccy, editable, shared, theme],
  );

  if (isLoading) {
    return (
      <Typography variant="body2" color="text.secondary" sx={{ mt: 2 }}>
        Loading plan…
      </Typography>
    );
  }
  if (isError || !data) {
    return (
      <Alert severity="error" sx={{ mt: 2 }}>
        {(error as Error)?.message ?? 'Case not found'}
      </Alert>
    );
  }

  const stage = data.status as PlanStage;
  const nextActions: [string, string][] = Object.entries(ACTION_LABELS).filter(([action]) => {
    if (action === 'resend') return data.status === 'rejected';
    // Settle only on the desk: it owns the FX readiness gate and the SettlementConfirmDialog.
    if (action === 'settle') return false;
    if (action === 'propose' && data.origin === 'stock_action') return false;
    return (data.allowed_next ?? []).includes(ACTION_TARGET[action]);
  });
  const canSettleOnDesk = (data.allowed_next ?? []).includes('settled');
  const proposedValue = proposedEdit || (data.fx_proposed_rate != null ? String(data.fx_proposed_rate) : '');

  return (
    <Stack spacing={2} sx={{ mt: 2 }} data-testid="plan-workspace">
      <Stack direction={{ xs: 'column', md: 'row' }} justifyContent="space-between" alignItems={{ md: 'flex-end' }} spacing={1}>
        <Box sx={{ minWidth: 0 }}>
          <Button size="small" onClick={onBack} sx={{ ml: -1, mb: 0.25 }}>
            ‹ All plans
          </Button>
          <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
            <Typography variant="h6" sx={{ fontWeight: 650, lineHeight: 1.2 }}>
              {data.case_name || data.case_code}
            </Typography>
            <StatusChip label={STAGE_LABEL[stage] ?? data.status} tone={stageTone(data.status)} />
            <Typography variant="caption" color="text.secondary">
              {data.case_code} · {data.customer_name} · {ORIGIN_LABEL[data.origin ?? 'native'] ?? data.origin}
            </Typography>
          </Stack>
        </Box>
        <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap>
          <Button
            size="small"
            variant="outlined"
            startIcon={<FileDownloadOutlinedIcon />}
            onClick={() => setExportOpen(true)}
            disabled={exportCase.isPending}
            data-testid="plan-export"
          >
            Export
          </Button>
          {nextActions.map(([action, label]) =>
            action === 'reject' ? (
              <Button key={action} size="small" variant="outlined" color="error" onClick={() => setRejectOpen(true)}>
                {label}
              </Button>
            ) : action === 'end' ? (
              <Button
                key={action}
                size="small"
                variant="contained"
                disabled={transition.isPending}
                onClick={() => {
                  setEndReason('');
                  setEndOpen(true);
                }}
                data-testid="plan-end"
              >
                {label}
              </Button>
            ) : action === 'approve' ? (
              <Button
                key={action}
                size="small"
                variant="contained"
                disabled={transition.isPending}
                onClick={() => {
                  setApproveRate('');
                  setApproveReason('');
                  setApproveOpen(true);
                }}
                data-testid="plan-approve"
              >
                {data.needs_reapproval ? 'Reapprove (over budget)' : label}
              </Button>
            ) : (
              <Button
                key={action}
                size="small"
                variant={action === 'cancel' ? 'outlined' : 'contained'}
                onClick={() => transition.mutate({ action })}
                data-testid={`plan-${action}`}
              >
                {label}
              </Button>
            ),
          )}
          <Button
            size="small"
            variant={canSettleOnDesk ? 'contained' : 'text'}
            component={NextLink}
            href={`/commercial-planner/cpor-cases/${caseId}`}
            data-testid="plan-open-desk"
          >
            {canSettleOnDesk ? 'Settle on the desk' : 'Settlement workspace'}
          </Button>
        </Stack>
      </Stack>

      <LifecycleRail
        stages={[...LIFECYCLE_STAGES]}
        labels={STAGE_LABEL}
        current={
          LIFECYCLE_STAGES.includes(data.status as (typeof LIFECYCLE_STAGES)[number])
            ? (data.status as (typeof LIFECYCLE_STAGES)[number])
            : undefined
        }
      />

      {data.needs_reapproval ? (
        <Alert severity="warning" data-testid="plan-needs-reapproval">
          Needs reapproval (over budget). Money ceiling exceeded or reapproval required — reapprove
          with over-budget confirmation, or reduce support / raise the tenant money ceiling.
        </Alert>
      ) : null}

      {data.import_review?.length ? (
        <Alert severity={data.import_review_decide === false ? 'info' : 'warning'} data-testid="plan-import-review">
          {data.import_review_decide === false ? 'About this imported case:' : 'Check this imported case:'}
          <Stack component="ul" sx={{ pl: 2, m: 0 }}>
            {data.import_review.map((note) => (
              <Typography component="li" variant="body2" key={note}>
                {note}
              </Typography>
            ))}
          </Stack>
        </Alert>
      ) : null}

      {data.last_comment ? (
        <Alert severity={data.status === 'rejected' ? 'warning' : 'info'} data-testid="plan-last-comment">
          PM comment: {data.last_comment}
        </Alert>
      ) : null}

      <Panel title="Plan parameters" subtitle="Customer, mechanic and window define the case; terms come from the customer’s defaults and can be overridden per line">
        <Box sx={{ display: 'grid', gap: 1.5, gridTemplateColumns: { xs: 'repeat(2, minmax(0, 1fr))', md: 'repeat(auto-fit, minmax(150px, 1fr))' } }}>
          <TextField size="small" label="Customer" value={data.customer_name ?? ''} disabled />
          <TextField size="small" label="Promotion type" value={data.promotion_type} disabled />
          <TextField size="small" label="Window start" value={data.window_start ?? ''} disabled />
          <TextField size="small" label="Window end" value={data.window_end ?? ''} disabled />
          <TextField
            size="small"
            label="Export template"
            value="Stored mapping profile"
            disabled
            helperText="Export writes this plan in the stored column layout."
          />
        </Box>
        <Stack
          direction="row"
          spacing={1}
          alignItems="center"
          flexWrap="wrap"
          useFlexGap
          sx={{ mt: 1.5 }}
          role="group"
          aria-label="FX basis"
          data-testid="plan-fx"
        >
          <Typography variant="body2" color="text.secondary">
            FX mode
          </Typography>
          {(['booked', 'floating'] as const).map((mode) => (
            <Button
              key={mode}
              size="small"
              variant={data.fx_mode === mode ? 'contained' : 'outlined'}
              aria-pressed={data.fx_mode === mode}
              disabled={!editable || patchFx.isPending}
              onClick={() => patchFx.mutate({ fx_mode: mode })}
              data-testid={`plan-fx-mode-${mode}`}
            >
              {mode}
            </Button>
          ))}
          {editable ? (
            <>
              <TextField
                size="small"
                type="number"
                label="Proposed ZAR/USD"
                value={proposedValue}
                onChange={(e) => setProposedEdit(e.target.value)}
                sx={{ width: 170 }}
                inputProps={{ 'data-testid': 'plan-fx-proposed-edit', step: '0.01' }}
              />
              <Button
                size="small"
                variant="outlined"
                disabled={patchFx.isPending || !(Number(proposedValue) > 0)}
                onClick={() => patchFx.mutate({ fx_proposed_rate: Number(proposedValue) })}
                data-testid="plan-fx-proposed-save"
              >
                Save proposed
              </Button>
            </>
          ) : (
            <Typography variant="caption" color="text.secondary">
              {data.fx_booked || (data.roe_snapshot != null && !data.missing_roe)
                ? `Booked ${data.roe_snapshot?.toFixed(2) ?? '—'}${data.fx_declared_by ? ` by ${data.fx_declared_by}` : ''}`
                : data.fx_proposed_rate != null
                  ? `Proposed ${data.fx_proposed_rate.toFixed(2)} · books at approval`
                  : 'No rate proposed'}
            </Typography>
          )}
        </Stack>
        {data.roe_snapshot != null && !data.missing_roe ? (
          <Typography
            variant="caption"
            color="text.secondary"
            sx={{ display: 'block', mt: 1 }}
            data-testid="plan-fx-basis"
          >
            {fxBasisText(data)}
          </Typography>
        ) : null}
        <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 1 }}>
          Header fields are editable only in draft or rejected — the same rule as the settlement workspace.
        </Typography>
      </Panel>

      <CaseCustomersPanel customers={data.customers} currency={ccy} />

      <HeadlineStrip columns={5}>
        <HeadlineFigure
          label="Lines"
          value={lines.length}
          compact
          caption={`${flagCount} flag${flagCount === 1 ? '' : 's'} · none block`}
          severity={flagCount ? 'warn' : 'neutral'}
        />
        <HeadlineFigure label="Estimated units" value={fmtInt(units)} compact caption="Sum of line estimate qty" />
        <HeadlineFigure
          label="Total support"
          value={
            <DualMoney
              amount={support}
              currencyCode={ccy}
              roeSnapshot={data.roe_snapshot}
              missingRoe={data.missing_roe}
              testId="plan-total-support"
            />
          }
          compact
          caption={
            support == null
              ? `${COST_MISSING}: the support is not known`
              : unknownLines
                ? `Sum of line support, without ${fmtInt(unknownLines)} ${unknownLines === 1 ? 'line' : 'lines'} with no cost`
                : 'Sum of line support'
          }
        />
        <HeadlineFigure
          label={budgetPeriod ? `Budget drawn, ${budgetPeriod}` : 'Budget drawn'}
          testId="plan-budget"
          value={budgetPct == null ? (budgetRead.status === 'partial' ? 'Partial' : '—') : `${budgetPct}%`}
          compact
          severity={overBudget ? 'bad' : budgetPct == null ? 'neutral' : 'good'}
          caption={overBudget ? `Over the reservation: flagged, not blocked. ${budgetText}` : budgetText}
        />
        <HeadlineFigure
          label="On shelf today"
          value="—"
          compact
          caption="Listing activation is not on these lines yet — open Market & Listings"
        />
      </HeadlineStrip>

      <Panel
        title="Lines"
        subtitle={
          editable
            ? 'Edit SRP, dealer % and units in the grid; dealer price, support and totals recompute on the server. Click a row for the evidence behind it.'
            : 'Read-only at this stage. Click a row for the evidence behind it. Line edits are draft or rejected only.'
        }
        actions={
          <Stack direction="row" spacing={1}>
            <Tooltip
              title={
                editable
                  ? 'Fills empty lines with the suggested quantity. A quantity you typed is kept.'
                  : 'Line quantities can be filled in draft or rejected only.'
              }
              arrow
            >
              <span>
                <Button
                  size="small"
                  variant="text"
                  disabled={!editable || applyQty.isPending}
                  onClick={() => applyQty.mutate()}
                  data-testid="plan-use-cip-qty"
                >
                  Use suggested quantities
                </Button>
              </span>
            </Tooltip>
            {editable ? (
              <Button size="small" variant="outlined" onClick={() => setAddOpen(true)} data-testid="plan-add-line">
                Add line
              </Button>
            ) : null}
          </Stack>
        }
        flush
      >
        {isMobile ? (
          <Stack spacing={1} sx={{ px: 2, pb: 2 }}>
            {lines.map((l) => (
              <Card key={l.id} variant="outlined" sx={{ boxShadow: 'none' }}>
                <CardActionArea onClick={() => setSelectedLine(l.id)}>
                  <CardContent sx={{ py: 1.25, '&:last-child': { pb: 1.25 } }}>
                    <Typography variant="body2" sx={{ fontWeight: 600 }}>
                      {l.product_name}
                    </Typography>
                    <Typography variant="caption" color="text.secondary">
                      {l.product_sku} · SRP {notInFile(l, 'srp') ?? fmtMoney(l.srp, ccy)}
                      {shared && l.customer_name ? ` · ${l.customer_name}` : ''}
                      {l.cancelled_in_file ? ' · cancelled in the file' : ''}
                    </Typography>
                    <Stack direction="row" spacing={2} sx={{ mt: 0.75 }}>
                      <Typography variant="caption">
                        Support/unit <b>{fmtMoney(l.support_unit, ccy)}</b>
                      </Typography>
                      <Typography variant="caption">
                        Units <b>{fmtInt(l.estimate_qty)}</b>
                      </Typography>
                      <Typography variant="caption">
                        Line <b>{lineSupportText(l, ccy)}</b>
                      </Typography>
                    </Stack>
                  </CardContent>
                </CardActionArea>
              </Card>
            ))}
          </Stack>
        ) : (
          <Box sx={{ '& .lab-editable': { bgcolor: alpha(theme.palette.primary.main, theme.palette.mode === 'dark' ? 0.08 : 0.05) } }}>
            <EnterpriseDataGrid<CporCaseLine>
              rowData={lines}
              columnDefs={columnDefs}
              height={280}
              gridOptions={{
                onCellClicked: (e: CellClickedEvent<CporCaseLine>) => e.data && !e.colDef.editable && setSelectedLine(e.data.id),
                onCellValueChanged: onCell,
                getRowId: (p) => String(p.data.id),
                singleClickEdit: true,
                stopEditingWhenCellsLoseFocus: true,
              }}
            />
          </Box>
        )}
      </Panel>

      <VoidedLinesPanel
        caseId={caseId}
        lines={data.voided_lines}
        currency={ccy}
        canRestore={Boolean(data.can_void_lines)}
        showCustomer={shared || (data.voided_lines ?? []).some((l) => l.customer_id !== data.customer_id)}
      />

      <CaseMarginPanel caseId={caseId} />

      <Box sx={{ display: 'grid', gap: 2, gridTemplateColumns: { xs: 'minmax(0, 1fr)', xl: 'repeat(2, minmax(0, 1fr))' } }}>
        <Panel title="Comparable cases — same customer & family" subtitle="Ranked from stored cases (never a forecast)." flush>
          <Box sx={{ px: 2, pb: 1 }}>
            <CporComparableCasesPanel caseId={caseId} />
          </Box>
        </Panel>
        <Panel title="Where this plan draws from" subtitle="Cross-domain evidence, each a link to its owning workflow" flush>
          <Stack spacing={0.25} sx={{ px: 1, pb: 1 }}>
            <PanelRow
              severity="neutral"
              primary="Stock cover per line"
              secondary="Cover is derived SOH — not stored on the case line"
              figure="Stock & Sell-through"
              onClick={() => router.push('/stock?lens=cover')}
            />
            <PanelRow
              severity="neutral"
              primary="Lineup forecast & budget reservation"
              secondary={budgetText}
              figure="Planning"
              onClick={() => router.push('/commercial-planner')}
            />
            {budgetRead.missingSku ? (
              <Box sx={{ px: 1.5, pb: 1 }}>
                <SkuGapsLink items={budgetRead.missingSku} period={budgetRead.period} />
              </Box>
            ) : null}
            <PanelRow
              severity="neutral"
              primary="Listings for these SKUs"
              secondary="Activation vs covering line SRP lives in Market & Listings, not on this grid"
              figure="Market & Listings"
              onClick={() => router.push('/listing-capture?tab=registry')}
            />
            <PanelRow
              severity="neutral"
              primary="Competitor products"
              secondary="Product-vs-product mappings — nothing inferred about customers"
              figure="Market › Competition"
              onClick={() => router.push('/competition?tab=mappings')}
            />
            <PanelRow
              severity="neutral"
              primary="Customer terms"
              secondary="Dealer margin and rebate defaults feeding the waterfall"
              figure="Terms & assumptions"
              onClick={() => router.push('/admin/customer-commercial-terms')}
            />
          </Stack>
        </Panel>
      </Box>

      <Box sx={{ display: 'grid', gap: 2, gridTemplateColumns: { xs: '1fr', md: 'repeat(2, minmax(0, 1fr))' } }}>
        <Panel title="Validation" subtitle="Flags explain; they never block a save." flush>
          <Stack spacing={0.25} sx={{ px: 1, pb: 1 }}>
            {lines.flatMap((l) => (l.flags ?? []).map((f) => ({ l, f }))).map(({ l, f }) => (
              <PanelRow
                key={`${l.id}-${f}`}
                severity={f.startsWith('no_cost') ? 'danger' : 'warning'}
                primary={l.product_sku ?? String(l.id)}
                secondary={f}
                onClick={() => setSelectedLine(l.id)}
              />
            ))}
            {overBudget ? (
              <PanelRow severity="warning" primary="Budget" secondary={`${budgetPct}% of the ${budgetPeriod} reservation is drawn. Flag only.`} />
            ) : null}
            {!flagCount && !overBudget ? (
              <Stack direction="row" spacing={1} alignItems="center" sx={{ px: 1.5, py: 1 }}>
                <CheckCircleOutlineIcon fontSize="small" color="success" />
                <Typography variant="body2">No flags on this plan.</Typography>
              </Stack>
            ) : null}
          </Stack>
        </Panel>
        <Panel title="Export target" subtitle="The plan leaves CIP as a versioned workbook recorded on the case">
          <Stack spacing={1} sx={{ px: 1.5, pb: 1.5 }}>
            <Typography variant="body2" sx={{ fontWeight: 600 }}>
              Stored column layout
            </Typography>
            <Typography variant="caption" color="text.secondary">
              Export writes the plan in the mapping profile learned from an example workbook.
              The older fixed workbook is a separate route and is not this download.
            </Typography>
          </Stack>
        </Panel>
      </Box>
      <CapabilityLedger items={PLANNER_CAPABILITIES.slice(0, 5)} title="What works on this screen" />

      <LineEvidencePanel
        line={line}
        suggestion={line ? qtyById.get(line.id) : undefined}
        suggestionState={qtyPreview.status}
        caseCode={data.case_code}
        currency={ccy}
        caseId={caseId}
        onClose={() => setSelectedLine(null)}
        onVoid={data.can_void_lines && line ? () => setVoidLine(line) : undefined}
      />

      <VoidLineDialog
        caseId={caseId}
        line={voidLine}
        onClose={() => setVoidLine(null)}
        onVoided={() => {
          setVoidLine(null);
          setSelectedLine(null);
          setToast('Line voided. It is listed under Voided lines.');
        }}
      />

      <Dialog open={endOpen} onClose={() => !transition.isPending && setEndOpen(false)} maxWidth="sm" fullWidth>
        <DialogTitle>End {data.case_code}</DialogTitle>
        <DialogContent>
          <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>
            Ending before the customer&apos;s sales cover the window is allowed. A reason is required,
            and settlement keeps the gap.
          </Typography>
          <TextField
            label="Reason"
            value={endReason}
            onChange={(e) => setEndReason(e.target.value)}
            fullWidth
            multiline
            minRows={2}
            required
            inputProps={{ 'data-testid': 'plan-end-reason' }}
          />
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setEndOpen(false)} disabled={transition.isPending}>
            Cancel
          </Button>
          <Button
            variant="contained"
            disabled={transition.isPending || !endReason.trim()}
            onClick={() => transition.mutate({ action: 'end', comment: endReason.trim() })}
            data-testid="plan-end-confirm"
          >
            End window
          </Button>
        </DialogActions>
      </Dialog>

      <Dialog open={rejectOpen} onClose={() => setRejectOpen(false)} maxWidth="sm" fullWidth>
        <DialogTitle>Reject {data.case_code}</DialogTitle>
        <DialogContent>
          <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>
            Proposed cannot return to draft. Reject records a reason; the author can resend.
          </Typography>
          <TextField
            label="Comment"
            value={rejectComment}
            onChange={(e) => setRejectComment(e.target.value)}
            fullWidth
            multiline
            minRows={2}
          />
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setRejectOpen(false)}>Cancel</Button>
          <Button
            variant="contained"
            color="error"
            disabled={!rejectComment.trim()}
            onClick={() => transition.mutate({ action: 'reject', comment: rejectComment.trim() })}
          >
            Reject
          </Button>
        </DialogActions>
      </Dialog>

      <Dialog
        open={approveOpen}
        onClose={() => !transition.isPending && setApproveOpen(false)}
        maxWidth="xs"
        fullWidth
        aria-labelledby="plan-approve-title"
      >
        <DialogTitle id="plan-approve-title">
          {data.needs_reapproval ? `Reapprove ${data.case_code} and book FX` : `Approve ${data.case_code} and book FX`}
        </DialogTitle>
        <DialogContent>
          <Typography variant="body2" color="text.secondary" sx={{ mt: 1, mb: 1.5 }}>
            The rate books at approval from the stored daily rate for the case date
            {data.window_start ? ` (${data.window_start})` : ''} and is not revisited afterwards
            (default mode: booked). The proposed rate is kept apart. Leave the field empty to book the
            stored rate, or enter a rate and say why.
          </Typography>
          <TextField
            size="small"
            type="number"
            label="Manual rate, ZAR per USD (optional)"
            value={approveRate}
            onChange={(e) => setApproveRate(e.target.value)}
            fullWidth
            placeholder={data.fx_proposed_rate != null ? `Stored rate · proposed ${data.fx_proposed_rate.toFixed(2)}` : 'Stored rate'}
            helperText={
              data.needs_reapproval ? 'Over-budget reapproval keeps the rate already booked.' : undefined
            }
            inputProps={{ 'data-testid': 'plan-approve-fx-rate', step: '0.01' }}
          />
          {approveRate.trim() ? (
            <TextField
              size="small"
              label="Reason for the manual rate"
              value={approveReason}
              onChange={(e) => setApproveReason(e.target.value)}
              fullWidth
              required
              sx={{ mt: 1.5 }}
              inputProps={{ 'data-testid': 'plan-approve-fx-reason' }}
            />
          ) : null}
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setApproveOpen(false)} disabled={transition.isPending}>
            Cancel
          </Button>
          <Button
            variant="contained"
            disabled={
              transition.isPending ||
              (approveRate.trim() !== '' && (!(Number(approveRate) > 0) || !approveReason.trim()))
            }
            onClick={() =>
              transition.mutate({
                action: 'approve',
                confirm_over_budget_reapproval: Boolean(data.needs_reapproval),
                fx_rate: approveRate.trim() ? Number(approveRate) : null,
                ...(approveRate.trim() ? { fx_rate_reason: approveReason.trim() } : {}),
              })
            }
            data-testid="plan-approve-confirm"
          >
            {data.needs_reapproval ? 'Reapprove and book' : 'Approve and book'}
          </Button>
        </DialogActions>
      </Dialog>

      <Dialog open={exportOpen} onClose={() => setExportOpen(false)} maxWidth="sm" fullWidth>
        <DialogTitle>Export {data.case_code}</DialogTitle>
        <DialogContent>
          <Stack spacing={2} sx={{ mt: 0.5 }}>
            <Typography variant="body2" color="text.secondary">
              This saves a workbook on the case so later approvals refer to an exact file.
              Columns come from the stored mapping profile
              {exportProfile ? ` (${exportProfile.display_name})` : ''}.
            </Typography>
            {!profilesQuery.isLoading && !exportProfile ? (
              <Alert severity="warning" variant="outlined">
                No mapping profile is stored. Learn a template from an example workbook before exporting.
              </Alert>
            ) : (
              <Alert severity="info" variant="outlined">
                The file uses that profile&apos;s headers. Flags on the quantities do not block this export.
              </Alert>
            )}
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setExportOpen(false)}>Cancel</Button>
          <Button
            variant="contained"
            disabled={exportCase.isPending || !exportProfile}
            onClick={() => {
              setExportOpen(false);
              exportCase.mutate();
            }}
            data-testid="plan-export-confirm"
          >
            Export XLSX
          </Button>
        </DialogActions>
      </Dialog>

      <Dialog open={addOpen} onClose={() => !addLine.isPending && setAddOpen(false)} maxWidth="sm" fullWidth>
        <DialogTitle>Add line</DialogTitle>
        <DialogContent>
          <Stack spacing={1.5} sx={{ pt: 1 }}>
            {notConfiguredCodes(addLine.error).length ? (
              <TenantConfigNotice codes={notConfiguredCodes(addLine.error)} />
            ) : null}
            <EntitySearchAutocomplete<ProductPick>
              label="Product"
              value={product}
              onChange={setProduct}
              getOptionLabel={(o) => `${o.sku} — ${o.name}`}
              fetchOptions={async (query, signal) => {
                const q = query.trim();
                const res = await apiGet<{ items: ProductPick[] }>(
                  `/api/v1/products?page=1&page_size=25${q ? `&q=${encodeURIComponent(q)}` : ''}`,
                  { signal },
                );
                return res.items ?? [];
              }}
            />
            <TextField size="small" label="Promo SRP" value={srp} onChange={(e) => setSrp(e.target.value)} />
            <TextField size="small" label="Estimate qty" value={estimate} onChange={(e) => setEstimate(e.target.value)} />
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setAddOpen(false)}>Cancel</Button>
          <Button variant="contained" disabled={!product || addLine.isPending} onClick={() => addLine.mutate()}>
            Add
          </Button>
        </DialogActions>
      </Dialog>

      <Snackbar open={!!toast} autoHideDuration={4500} onClose={() => setToast(null)} message={toast} anchorOrigin={{ vertical: 'bottom', horizontal: 'center' }} />
    </Stack>
  );
}

function LineEvidencePanel({
  line,
  suggestion,
  suggestionState,
  caseCode,
  currency,
  caseId,
  onClose,
  onVoid,
}: {
  line: CporCaseLine | null;
  suggestion?: CipQtyLine;
  suggestionState: 'pending' | 'error' | 'success';
  caseCode: string;
  currency: string | null;
  caseId: number;
  onClose: () => void;
  onVoid?: () => void;
}) {
  const { data: suggest } = useQuery({
    queryKey: ['cpor', 'cost-suggest', caseId, line?.id],
    queryFn: ({ signal }) =>
      apiGet<{
        cost_basis: number | null;
        cost_source: string | null;
        stored_cost_basis: number | null;
        flags: string[];
      }>(`/api/v1/cpor/cases/${caseId}/lines/${line!.id}/cost-suggest`, { signal }),
    enabled: !!line,
  });

  return (
    <EntityContextPanel
      open={!!line}
      onClose={onClose}
      kicker={line ? `${caseCode} · line ${line.id}` : undefined}
      title={line ? (line.product_name ?? line.product_sku ?? '') : ''}
      subtitle={line ? `${line.product_sku} · layer ${line.pod_quarter ?? '—'}` : undefined}
      width={500}
      figures={
        line ? (
          <HeadlineStrip columns={3}>
            <HeadlineFigure label="Support / unit" value={fmtMoney(line.support_unit, currency)} dense />
            <HeadlineFigure label="Dealer price" value={fmtMoney(line.dealer_price, currency)} dense />
            <HeadlineFigure
              label="Line support"
              value={fmtCompact(lineSupport(line), currency)}
              dense
              caption={[`${fmtInt(line.estimate_qty)} units`, lineSupportNote(line, currency)].filter(Boolean).join(' · ')}
            />
          </HeadlineStrip>
        ) : null
      }
      related={
        line
          ? [
              { label: 'Stock cover & sell-through', href: '/stock?lens=cover', hint: 'Stock & Sell-through' },
              { label: 'Monitored listings for this SKU', href: '/listing-capture?tab=registry', hint: 'Market & Listings' },
              {
                label: 'Competitor mappings',
                href: '/competition?tab=mappings',
                hint: 'Market › Competition · product vs product',
              },
              { label: 'Product master', href: '/admin/products', hint: 'Data & Stewardship' },
            ]
          : []
      }
      footer={
        line ? (
          <Stack direction="row" spacing={1}>
            <Button variant="outlined" size="small" onClick={onClose}>Close</Button>
            {onVoid ? (
              <Button variant="outlined" size="small" color="error" onClick={onVoid} data-testid="void-line">
                Void line…
              </Button>
            ) : null}
          </Stack>
        ) : null
      }
    >
      {line ? (
        <Stack spacing={2.5}>
          <Box>
            <Typography variant="caption" color="text.secondary" sx={{ textTransform: 'uppercase', letterSpacing: '0.06em' }}>
              Waterfall
            </Typography>
            <KeyValueList
              items={[
                ...(line.customer_name ? [{ k: 'Customer', v: line.customer_name }] : []),
                { k: 'Promo SRP', v: notInFile(line, 'srp') ?? fmtMoney(line.srp, currency) },
                { k: 'Dealer %', v: notInFile(line, 'dealer_margin_pct') ?? fmtPct(line.dealer_margin_pct) },
                { k: 'Dealer price', v: fmtMoney(line.dealer_price, currency) },
                { k: 'Cost basis', v: `${fmtMoney(line.cost_basis, currency)} · ${line.cost_source ?? '—'}` },
                { k: 'Support / unit', v: <b>{fmtMoney(line.support_unit, currency)}</b> },
                ...(line.no_support_due
                  ? [{ k: NO_SUPPORT_DUE, v: 'The cost is already lower than the dealer price, so this line counts as 0.' }]
                  : []),
              ]}
            />
          </Box>
          <Box>
            <Typography variant="caption" color="text.secondary" sx={{ textTransform: 'uppercase', letterSpacing: '0.06em' }}>
              Cost suggestion
            </Typography>
            <KeyValueList
              items={[
                { k: 'Stored', v: fmtMoney(suggest?.stored_cost_basis ?? line.cost_basis, currency) },
                { k: 'Suggested', v: fmtMoney(suggest?.cost_basis ?? null, currency) },
                { k: 'Source', v: suggest?.cost_source ?? '—' },
              ]}
            />
          </Box>
          {suggestion?.intelligence ? (
            <LineSuggestion intel={suggestion.intelligence} currency={currency ?? null} />
          ) : (
            <Typography variant="body2" color="text.secondary" data-testid="suggestion-missing">
              {suggestionState === 'error'
                ? 'The suggested price and quantity could not be loaded.'
                : suggestionState === 'pending'
                  ? 'Loading the suggested price and quantity…'
                  : 'No suggestion for this line. Another line of the same product carries it.'}
            </Typography>
          )}
          {(suggestion?.flags ?? []).includes('observed_cover_high') ? (
            <Typography variant="caption" color="warning.main" sx={{ display: 'block' }}>
              High cover is a flag. It does not block a save and it does not change the cover target.
            </Typography>
          ) : null}
          {(line.flags ?? []).length ? (
            <Alert severity="warning" variant="outlined">
              {line.flags.map((f) => (
                <Typography key={f} variant="body2">
                  {f}
                </Typography>
              ))}
            </Alert>
          ) : null}
        </Stack>
      ) : null}
    </EntityContextPanel>
  );
}
