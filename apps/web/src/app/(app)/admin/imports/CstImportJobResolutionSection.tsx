'use client';

import {
  Alert,
  Box,
  Button,
  Chip,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Stack,
  Table,
  TableHead,
  TableBody,
  TableRow,
  TableCell,
  TextField,
  Typography,
} from '@mui/material';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import type { BulkTableSelectionMode } from '@/components/bulkTable/BulkSelectionToolbar';
import { BulkSelectionToolbar } from '@/components/bulkTable/BulkSelectionToolbar';
import {
  confidenceBand,
  confidenceBandColor,
  confidenceBandLabel,
} from '@/features/import-steward/confidenceBand';
import { StewardBulkSection } from '@/features/import-steward/StewardBulkSection';
import { StewardResolutionPlanToolbar } from '@/features/import-steward/StewardResolutionPlanToolbar';
import { StewardPendingButton } from '@/features/import-steward/StewardPendingButton';
import type { StewardPlanApplyFeedback } from '@/features/import-steward/stewardEngine.types';
import { useStewardBulkSteward } from '@/features/import-steward/useStewardBulkSteward';
import { useStewardResolutionPlan } from '@/features/import-steward/useStewardResolutionPlan';
import { ImportStewardCandidateWorkspace } from '@/features/import-steward/ImportStewardCandidateWorkspace';
import { StewardCandidateFilters } from '@/features/import-steward/StewardCandidateFilters';
import { StewardCandidatesPagination } from '@/features/import-steward/StewardCandidatesPagination';
import { StewardEntityTabsBar, type StewardEntityTabCounts } from '@/features/import-steward/StewardEntityTabsBar';
import { StewardWorkspaceViewportShell } from '@/features/import-steward/StewardWorkspaceViewportShell';
import {
  defaultStewardCandidateFilterState,
  type StewardCandidateFilterState,
} from '@/features/import-steward/stewardCandidateFilterLogic';
import { computeImportStewardSelectionHeaderState } from '@/features/import-steward/importStewardSelectionUtils';
import type { ImportStewardCandidateRowBase } from '@/features/import-steward/importStewardCandidateWorkspace.types';
import { apiGet, apiPost, safeDisplayError } from '@/lib/api';

import { CstBulkActionInlineForm } from './CstBulkActionInlineForm';
import { CstCandidateStewardDrawer } from './CstCandidateStewardDrawer';
import {
  CST_ENTITY_TAB_DEFS,
  CST_IMPORT_STEWARD_CONFIG,
  formatCstEntityTabLabel,
  invalidateCstImportStewardQueries,
  type CstEntityTabId,
  type CstMappingCandidate,
  type CstMappingState,
} from './cstImportSteward.config';
import { CST_IMPORT_ENGINE_CONFIG } from './cstImportSteward.engineConfig';
import { importJobLoadReportQueryKey } from './ImportJobLoadReport';
import { useCstCandidatesPage } from './useCstCandidatesPage';

export type CstStewardRow = ImportStewardCandidateRowBase & {
  token: string;
  customerId?: number | null;
  customerName?: string | null;
  sourceProductIdentifiers: { label: string; values: string[] }[];
  plan_class?: string | null;
  ready?: boolean | null;
  suggestions?: CstMappingCandidate['suggestions'];
};

type CstEntityTabCounts = StewardEntityTabCounts<CstEntityTabId>;

function emptyCounts(): CstEntityTabCounts {
  return {
    product: { total: null, needsWork: null },
    location: { total: null, needsWork: null },
    customer: { total: null, needsWork: null },
  };
}

function defaultCstFiltersForTab(tab: CstEntityTabId): StewardCandidateFilterState {
  // Shared StewardEntityFilter has no `location`; tab scopes the API (entity filter is hidden).
  return {
    ...defaultStewardCandidateFilterState(),
    entity: tab === 'location' ? 'all' : tab,
    party: 'all',
    queue: 'needs_review',
  };
}

function statusFilterFromQueue(queue: string): string {
  if (queue === 'all') return 'all';
  if (queue === 'ignored') return 'ignored';
  if (queue === 'ready_to_map') return 'open';
  if (queue === 'no_match') return 'needs_review';
  return 'needs_review';
}

function formatCstPlanApplySummary(data: Record<string, unknown>): StewardPlanApplyFeedback {
  const applied = Number(data.applied ?? 0);
  const failed = Number(data.failed ?? 0);
  const skipped = Number(data.skipped_not_ready ?? 0);
  if (applied > 0 && failed === 0) {
    return { severity: 'success', message: `Applied ${applied} plan row(s).` };
  }
  if (applied > 0) {
    return {
      severity: 'warning',
      message: `Partial success: applied ${applied}, failed ${failed}, skipped ${skipped}.`,
    };
  }
  return {
    severity: 'warning',
    message: `No rows applied (failed ${failed}, skipped ${skipped}).`,
  };
}

function cstPlanSummaryChips(summary: Record<string, unknown>) {
  return (
    <>
      <Chip size="small" label={`Candidates ${String(summary.total ?? '—')}`} />
      <Chip
        size="small"
        color="success"
        variant="outlined"
        label={`Ready ${String(summary.ready ?? '—')}`}
      />
      <Chip
        size="small"
        color="warning"
        variant="outlined"
        label={`Needs work ${String(summary.not_ready ?? '—')}`}
      />
    </>
  );
}

const sourceProductFields = [
  { key: 'sales_model', label: 'Model' },
  { key: 'part_number', label: 'Part number' },
  { key: 'barcode', label: 'Barcode' },
  { key: 'customer_code', label: 'Retailer product code' },
  { key: 'any_identifier', label: 'Reported product code' },
] as const;

function sourceProductIdentifiers(context: CstMappingCandidate['context']) {
  const rows = context?.identifier_rows as { identifiers?: Record<string, string> }[] | undefined;
  if (!Array.isArray(rows)) return [];

  return sourceProductFields.flatMap(({ key, label }) => {
    const values = new Set(rows.flatMap(({ identifiers }) => {
      const value = identifiers?.[key];
      return typeof value === 'string' && value ? [value] : [];
    }));
    return values.size ? [{ label, values: [...values] }] : [];
  });
}

function filterCstStewardRows(rows: CstStewardRow[], search: string): CstStewardRow[] {
  if (!search) return rows;
  const needle = search.toLowerCase();
  return rows.filter(
    (r) =>
      r.token.toLowerCase().includes(needle) ||
      r.sourceProductIdentifiers.some(({ values }) => values.some((value) => value.toLowerCase().includes(needle))) ||
      r.status.toLowerCase().includes(needle) ||
      String(r.match_reason ?? '').toLowerCase().includes(needle) ||
      (r.suggestions ?? []).some((s) => s.label.toLowerCase().includes(needle)) ||
      String(r.row_count).includes(needle) ||
      (r.sample_raw_values ?? []).some((v) => String(v).toLowerCase().includes(needle))
  );
}

function ConfidenceBandCell({ score }: { score: number | null | undefined }) {
  const band = confidenceBand(score);
  if (band == null) {
    return (
      <Typography variant="body2" color="text.secondary" data-testid="cst-import-confidence-empty">
        —
      </Typography>
    );
  }
  return (
    <Stack direction="row" spacing={0.5} alignItems="center" justifyContent="flex-end">
      <Chip
        size="small"
        variant="outlined"
        color={confidenceBandColor(band)}
        label={confidenceBandLabel(band)}
        data-testid="cst-import-confidence-band"
      />
      <Typography variant="caption" color="text.secondary">
        {Number(score).toFixed(2)}
      </Typography>
    </Stack>
  );
}

export function CstImportJobResolutionSection({
  importJobId,
  onInvalidate: onInvalidateProp,
  initialTab,
  customerGroup: showCustomerTab,
  initialSearch,
  focusNormalizedKey,
}: {
  importJobId: number;
  onInvalidate?: () => void;
  initialTab?: CstEntityTabId;
  customerGroup?: boolean;
  initialSearch?: string;
  focusNormalizedKey?: string;
}) {
  const qc = useQueryClient();
  const startTab = initialTab ?? (showCustomerTab ? 'customer' : 'product');
  const [activeTab, setActiveTab] = useState<CstEntityTabId>(startTab);
  const [activeFilters, setActiveFilters] = useState<StewardCandidateFilterState>(() =>
    defaultCstFiltersForTab(startTab)
  );
  const [searchInput, setSearchInput] = useState(initialSearch ?? '');
  const [debouncedSearch, setDebouncedSearch] = useState(initialSearch?.trim() ?? '');
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const [bulkMode, setBulkMode] = useState<BulkTableSelectionMode>('normal');
  const [detailCandidate, setDetailCandidate] = useState<CstStewardRow | null>(null);
  const [actionFeedback, setActionFeedback] = useState<{
    message: string;
    severity: 'error' | 'warning';
  } | null>(null);
  const [actionMsg, setActionMsg] = useState<string | null>(null);
  const [planApplySummary, setPlanApplySummary] = useState<StewardPlanApplyFeedback | null>(null);
  const cstFocusAppliedRef = useRef(false);
  const cstTabInitRef = useRef(true);

  useEffect(() => {
    const t = window.setTimeout(() => setDebouncedSearch(searchInput.trim()), 300);
    return () => window.clearTimeout(t);
  }, [searchInput]);

  const statusParam = statusFilterFromQueue(activeFilters.queue);

  const onInvalidate = useCallback(() => {
    invalidateCstImportStewardQueries(qc, importJobId);
    onInvalidateProp?.();
  }, [importJobId, onInvalidateProp, qc]);

  /** After a map, ignore or load: refresh the candidates, the plan (no stale Ready count) and the load report. */
  const refreshAfterSteward = useCallback(() => {
    onInvalidate();
    void qc.invalidateQueries({ queryKey: importJobLoadReportQueryKey(importJobId) });
    void qc.refetchQueries({ queryKey: CST_IMPORT_ENGINE_CONFIG.resolutionSuggestionsQueryKeyPrefix(importJobId) });
  }, [importJobId, onInvalidate, qc]);

  const candidatesPage = useCstCandidatesPage(importJobId, activeTab, statusParam, { search: debouncedSearch });

  const mappingStateQuery = useQuery({
    queryKey: CST_IMPORT_STEWARD_CONFIG.mappingStateQueryKey(importJobId),
    queryFn: ({ signal }) =>
      apiGet<CstMappingState>(`/api/v1/imports/jobs/${importJobId}/cst-mapping-state`, { signal }),
    enabled: importJobId > 0,
  });

  const customerGroup = showCustomerTab ?? mappingStateQuery.data?.variable_customer_feed ?? false;
  const customerId = mappingStateQuery.data?.customer_id ?? null;

  const countsQuery = useQuery({
    queryKey: ['imports', 'cst-candidate-counts', importJobId, customerGroup],
    enabled: importJobId > 0,
    queryFn: async ({ signal }) => {
      const counts = emptyCounts();
      const tabs = CST_ENTITY_TAB_DEFS.filter(({id}) => customerGroup || id !== 'customer');
      await Promise.all(tabs.map(async ({id}) => {
        const path = `/api/v1/imports/jobs/${importJobId}/cst-candidates?skip=0&limit=1&entity=${id}`;
        const [all, open] = await Promise.all(['all', 'open'].map((status) =>
          apiGet<{ total: number }>(`${path}&status=${status}`, { signal })));
        counts[id] = {total: all.total, needsWork: open.total};
      }));
      return counts;
    },
  });

  const counts = countsQuery.data ?? emptyCounts();

  const stewardRows: CstStewardRow[] = useMemo(
    () =>
      candidatesPage.candidates.map((c) => ({
        id: c.id,
        entity_type: c.entity_type,
        normalized_key: c.normalized_key,
        token: activeTab === 'customer' ? c.sample_raw_values?.[0] || 'Blank customer name' : c.normalized_key,
        customerId: c.customer_id,
        customerName: c.customer_name,
        sourceProductIdentifiers: sourceProductIdentifiers(c.context),
        row_count: c.row_count,
        total_units: c.total_units ?? null,
        total_reported_value: c.total_reported_value ?? null,
        sample_raw_values: c.sample_raw_values ?? [],
        status: c.status,
        plan_class: c.plan_class ?? null,
        ready: c.ready ?? null,
        match_reason: c.match_reason ?? null,
        confidence_score: c.confidence_score ?? null,
        context: c.context ?? null,
        suggestions: c.suggestions ?? [],
        suggested_entity_id: c.suggested_entity_id,
      })),
    [candidatesPage.candidates, activeTab]
  );

  const filteredRows = useMemo(
    () => filterCstStewardRows(stewardRows, debouncedSearch),
    [stewardRows, debouncedSearch]
  );

  useEffect(() => {
    if (cstFocusAppliedRef.current) return;
    const needle = (focusNormalizedKey || initialSearch || '').trim();
    if (!needle) return;
    const row = filteredRows.find((r) => r.normalized_key === needle || r.token === needle);
    if (!row) return;
    setDetailCandidate(row);
    cstFocusAppliedRef.current = true;
  }, [filteredRows, focusNormalizedKey, initialSearch]);

  const plan = useStewardResolutionPlan({
    importJobId,
    candidates: filteredRows,
    onInvalidate: refreshAfterSteward,
    setSelectedIds,
    setPlanApplySummary,
    config: CST_IMPORT_ENGINE_CONFIG,
    formatPlanApplySummary: formatCstPlanApplySummary,
  });

  const bulk = useStewardBulkSteward({
    importJobId,
    selectedIds,
    setSelectedIds,
    setBulkMode,
    onInvalidate: refreshAfterSteward,
    onPlanRefresh: () => plan.refreshSuggestions(),
    onEvictResolvedCandidates: plan.evictResolvedCandidates,
    onShrinkPlanScope: plan.shrinkPlanScope,
    config: CST_IMPORT_ENGINE_CONFIG,
  });

  const planSummary = plan.suggestionsQuery.data?.summary as Record<string, unknown> | undefined;

  const openBulkWorkflow = (action: string) => {
    setBulkMode('selecting');
    bulk.setBulkAction(action);
    if (action === 'resolve_product') {
      bulk.setBulkProductId('');
    }
  };

  const closeBulkForm = () => {
    setBulkMode('normal');
    setSelectedIds([]);
    bulk.setBulkProductId('');
    bulk.setBulkAction('ignore');
  };

  useEffect(() => {
    if (cstTabInitRef.current) {
      cstTabInitRef.current = false;
      return;
    }
    setDetailCandidate(null);
    setSelectedIds([]);
    setBulkMode('normal');
    if (!initialSearch) {
      setSearchInput('');
      setDebouncedSearch('');
    }
    setActiveFilters(defaultCstFiltersForTab(activeTab));
  }, [importJobId, activeTab, initialSearch]);

  useEffect(() => {
    setDetailCandidate(null);
    setSelectedIds([]);
  }, [candidatesPage.page, candidatesPage.pageSize, statusParam]);

  const selectedIdSet = useMemo(() => new Set(selectedIds), [selectedIds]);
  const visibleRowIds = useMemo(() => filteredRows.map((r) => r.id), [filteredRows]);
  const selectionHeader = useMemo(
    () => computeImportStewardSelectionHeaderState(visibleRowIds, selectedIdSet),
    [visibleRowIds, selectedIdSet]
  );

  const workspaceSelection = useMemo(
    () => ({
      selectedIds: selectedIdSet,
      visibleRowIds,
      headerState: selectionHeader,
      onToggle: (rowId: number) => {
        setSelectedIds((prev) =>
          prev.includes(rowId) ? prev.filter((x) => x !== rowId) : [...prev, rowId]
        );
      },
      onToggleAllVisible: () => {
        const allSelected = visibleRowIds.every((id) => selectedIdSet.has(id));
        setSelectedIds(
          allSelected
            ? selectedIds.filter((id) => !visibleRowIds.includes(id))
            : [...new Set([...selectedIds, ...visibleRowIds])]
        );
      },
    }),
    [selectedIdSet, visibleRowIds, selectionHeader, selectedIds]
  );

  const effectiveDetailCandidate = useMemo(() => {
    if (detailCandidate == null) return null;
    return filteredRows.find((c) => c.id === detailCandidate.id) ?? detailCandidate;
  }, [detailCandidate, filteredRows]);

  const resolveMutation = useMutation({
    mutationFn: async (args: { candidateId: number; entityId: number }) =>
      apiPost(`/api/v1/imports/jobs/${importJobId}/cst-candidates/${args.candidateId}/resolve`, {
        entity_id: args.entityId,
      }),
    onSuccess: () => {
      setActionMsg('Mapped. Its rows are matched and load when you apply.');
      setActionFeedback(null);
      refreshAfterSteward();
    },
    onError: (e) => setActionFeedback({ message: safeDisplayError(e), severity: 'error' }),
  });

  const ignoreMutation = useMutation({
    mutationFn: async (candidateId: number) =>
      apiPost(`/api/v1/imports/jobs/${importJobId}/cst-candidates/${candidateId}/ignore`, {}),
    onSuccess: () => {
      setActionMsg('Ignored candidate.');
      setActionFeedback(null);
      refreshAfterSteward();
    },
    onError: (e) => setActionFeedback({ message: safeDisplayError(e), severity: 'error' }),
  });

  const restoreMutation = useMutation({
    mutationFn: async (candidateId: number) =>
      apiPost(`/api/v1/imports/jobs/${importJobId}/cst-candidates/${candidateId}/restore`, {}),
    onSuccess: () => {
      setActionMsg('Brought back. Its rows need a match again; nothing was matched or loaded.');
      setActionFeedback(null);
      refreshAfterSteward();
    },
    onError: (e) => setActionFeedback({ message: safeDisplayError(e), severity: 'error' }),
  });

  const showingIgnored = activeFilters.queue === 'ignored';

  const busy =
    resolveMutation.isPending ||
    ignoreMutation.isPending ||
    restoreMutation.isPending ||
    bulk.bulkPreview.isPending ||
    bulk.bulkApply.isPending;

  const candidatesLoading =
    candidatesPage.query.isLoading ||
    (candidatesPage.query.isFetching && stewardRows.length === 0);

  return (
    <Stack spacing={1.5} data-testid="cst-import-job-resolution-section">
      {(mappingStateQuery.data?.blocking_errors ?? []).length > 0 ? (
        <Alert severity="error" data-testid="cst-import-blocking-errors">
          {(mappingStateQuery.data?.blocking_errors ?? []).join(' · ')}
        </Alert>
      ) : null}
      {actionMsg ? (
        <Alert severity="success" onClose={() => setActionMsg(null)} data-testid="cst-import-action-msg">
          {actionMsg}
        </Alert>
      ) : null}
      {planApplySummary ? (
        <Alert severity={planApplySummary.severity} onClose={() => setPlanApplySummary(null)}>
          {planApplySummary.message}
        </Alert>
      ) : null}
      {candidatesPage.query.isError ? (
        <Alert severity="error" data-testid="cst-import-load-error">
          {safeDisplayError(candidatesPage.query.error)}
        </Alert>
      ) : null}

      <StewardResolutionPlanToolbar
        plan={{
          candidatesCount: filteredRows.length,
          readyCount: plan.readyPlanCandidateIds.length,
          suggestionsQuery: plan.suggestionsQuery,
        }}
        testIds={CST_IMPORT_ENGINE_CONFIG.planToolbarTestIds}
        copy={CST_IMPORT_ENGINE_CONFIG.planToolbarCopy}
        onApplyAllReady={() => plan.setApplyAllConfirmOpen(true)}
        applyAllPending={plan.applyResolutionPlan.isPending}
        applyAllDisabled={
          plan.readyPlanCandidateIds.length === 0 || plan.applyResolutionPlan.isPending
        }
        applyAllLabel={`Apply all ready (${plan.readyPlanCandidateIds.length})`}
        applyAllTestId="cst-resolution-plan-apply-all"
        summaryChipsSlot={planSummary ? cstPlanSummaryChips(planSummary) : undefined}
      />
      {stewardRows.length > 0 ? (
        <Typography variant="caption" color="text.secondary">
          Refresh plan uses the suggestions saved for this job. Open a row to see its match evidence or search Product Master.
        </Typography>
      ) : null}

      <Dialog
        open={plan.applyAllConfirmOpen}
        onClose={() => plan.setApplyAllConfirmOpen(false)}
        data-testid="cst-resolution-plan-apply-all-dialog"
      >
        <DialogTitle>Apply all ready rows?</DialogTitle>
        <DialogContent>
          <Typography variant="body2">
            Review the targets for {plan.readyPlanCandidateIds.length} ready candidates.
          </Typography>
          <Table size="small" aria-label="Ready mappings">
            <TableHead><TableRow>
              <TableCell>Source token</TableCell><TableCell>Target</TableCell>
              <TableCell align="right">Rows</TableCell>
            </TableRow></TableHead>
            <TableBody>{plan.planTableRows.filter((r) => r.ready === true).map((r) => (
              <TableRow key={String(r.candidate_id)}>
                <TableCell>{String(r.token ?? '')}</TableCell>
                <TableCell>{String(r.suggested_target_label ?? r.suggested_target_id ?? '')}</TableCell>
                <TableCell align="right">{String(r.row_count ?? '')}</TableCell>
              </TableRow>
            ))}</TableBody>
          </Table>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => plan.setApplyAllConfirmOpen(false)}>Cancel</Button>
          <StewardPendingButton
            variant="contained"
            pending={plan.applyResolutionPlan.isPending}
            pendingLabel="Applying…"
            onClick={() => {
              plan.setApplyAllConfirmOpen(false);
              void plan.applyResolutionPlan.mutateAsync(plan.readyPlanCandidateIds).catch(() => {});
            }}
            data-testid="cst-resolution-plan-apply-all-confirm"
          >
            Apply all ready
          </StewardPendingButton>
        </DialogActions>
      </Dialog>

      <StewardWorkspaceViewportShell
        rootTestId="cst-import-steward-viewport"
        bordered
        left={
          <ImportStewardCandidateWorkspace
            listDomainId={CST_IMPORT_STEWARD_CONFIG.listDomainId}
            importJobId={importJobId}
            copy={CST_IMPORT_STEWARD_CONFIG.listShellCopy}
            openRows={stewardRows}
            filteredRows={filteredRows}
            isLoading={candidatesLoading}
            busy={busy}
            embedded
            keepTableWhenFilterEmpty
            rootTestId="cst-import-candidate-workspace"
            filtersRegionTestId="cst-import-filters-region"
            actionFeedback={
              actionFeedback
                ? {
                    ...actionFeedback,
                    onDismiss: () => setActionFeedback(null),
                  }
                : null
            }
            columns={[
              ...(customerGroup && activeTab !== 'customer' ? [{
                id: 'customer',
                header: 'Customer',
                cell: (row: CstStewardRow) => row.customerName ?? '',
              }] : []),
              {
                id: 'token',
                header: activeTab === 'product' ? 'Product in report' : activeTab === 'customer' ? 'Customer in report' : 'Location in report',
                cell: (r) => r.sourceProductIdentifiers.length ? (
                  <Stack spacing={0.25} sx={{ overflowWrap: 'anywhere' }}>
                    {r.sourceProductIdentifiers.map(({ label, values }) => (
                      <Typography key={label} variant="caption" color="text.secondary">
                        {label}{' '}
                        <Box component="span" sx={{ color: 'text.primary', fontWeight: 600 }}>
                          {values.join(', ')}
                        </Box>
                      </Typography>
                    ))}
                  </Stack>
                ) : (
                  <Typography variant="body2" sx={{ fontWeight: 600, wordBreak: 'break-word' }}>
                    {r.token}
                  </Typography>
                ),
              },
              {
                id: 'rows',
                header: 'Rows',
                align: 'right',
                cell: (r) => r.row_count,
              },
              {
                id: 'units',
                header: 'Units',
                align: 'right',
                cell: (r) => (r.total_units != null ? String(r.total_units) : '—'),
              },
              {
                id: 'value',
                header: 'Reported value',
                align: 'right',
                cell: (r) => r.total_reported_value?.toLocaleString() ?? '?',
              },
              {
                id: 'status',
                header: 'Status',
                cell: (r) => {
                  const by = r.context?.steward_restored_by;
                  const at = String(r.context?.steward_restored_at ?? '').slice(0, 10);
                  return (
                    <Stack spacing={0.25} alignItems="flex-start">
                      <Chip size="small" label={r.status} />
                      {at ? (
                        <Typography variant="caption" color="text.secondary">
                          Brought back{by ? ` by ${String(by)}` : ''}, {at}
                        </Typography>
                      ) : null}
                    </Stack>
                  );
                },
              },
              {
                id: 'plan_class',
                header: 'Plan',
                cell: (r) =>
                  r.plan_class ? (
                    <Chip size="small" label={String(r.plan_class).replace(/_/g, ' ')} />
                  ) : (
                    <Typography variant="body2" color="text.secondary">
                      —
                    </Typography>
                  ),
              },
              {
                id: 'top_suggestion',
                header: 'Top suggestion',
                cell: (r) => {
                  const top = r.suggestions?.[0];
                  if (!top) {
                    return (
                      <Typography variant="body2" color="text.secondary">
                        No suggestion
                      </Typography>
                    );
                  }
                  return (
                    <Stack spacing={0.25} sx={{ minWidth: 0 }}>
                      <Typography variant="body2" sx={{ fontWeight: 600, wordBreak: 'break-word' }}>
                        {top.label}
                      </Typography>
                      <Typography variant="caption" color="text.secondary" noWrap>
                        {r.match_reason ?? top.reason}
                      </Typography>
                    </Stack>
                  );
                },
              },
              {
                id: 'confidence',
                header: 'Confidence',
                align: 'right',
                cell: (r) => (
                  <ConfidenceBandCell score={r.confidence_score ?? r.suggestions?.[0]?.score} />
                ),
              },
              {
                id: 'actions',
                header: 'Actions',
                cell: (r) => (
                  <Button
                    size="small"
                    variant="text"
                    disabled={busy}
                    onClick={(e) => {
                      e.stopPropagation();
                      setDetailCandidate(r);
                    }}
                    data-testid={`cst-import-row-map-${r.id}`}
                  >
                    Map…
                  </Button>
                ),
              },
            ]}
            selection={workspaceSelection}
            onRowClick={(row) => setDetailCandidate(row)}
            getRowSx={(row) => {
              const selected = selectedIdSet.has(row.id);
              const drawerOpen = effectiveDetailCandidate?.id === row.id;
              if (selected || drawerOpen) {
                return { bgcolor: 'action.selected', cursor: 'pointer' };
              }
              return { cursor: 'pointer' };
            }}
            tabsSlot={
              <StewardEntityTabsBar
                tabs={CST_ENTITY_TAB_DEFS.filter(({ id }) => customerGroup || id !== 'customer')}
                activeTab={activeTab}
                onChange={setActiveTab}
                counts={counts}
                busy={busy}
                testIdPrefix="cst-import"
                ariaLabel="Sell-through entity resolution"
                formatTabAriaLabel={formatCstEntityTabLabel}
              />
            }
            filtersSlot={
              <Stack spacing={1}>
                <StewardCandidateFilters
                  filters={activeFilters}
                  onChange={setActiveFilters}
                  visibleCount={filteredRows.length}
                  totalCount={candidatesPage.total}
                  hideEntityFilter
                  hidePartyFilter
                  hideProvisionalQueue
                  hideMatchToggles
                  showIgnoredQueue
                  clearToDefault={() => defaultCstFiltersForTab(activeTab)}
                  isAtDefault={(f) =>
                    f.queue === 'needs_review' && f.entity === activeTab && f.party === 'all'
                  }
                />
                <TextField
                  size="small"
                  label={activeTab === 'product' ? 'Search model, barcode or product code' : activeTab === 'customer' ? 'Search customer names' : 'Search locations'}
                  value={searchInput}
                  onChange={(e) => setSearchInput(e.target.value)}
                  data-testid="cst-import-search"
                />
              </Stack>
            }
            toolbarSlot={
              <Stack spacing={1} data-testid="cst-import-bulk-toolbar">
                {bulkMode === 'selecting' ? (
                  <BulkSelectionToolbar
                    mode={bulkMode}
                    selectedCount={selectedIds.length}
                    visibleRowCount={filteredRows.length}
                    busy={busy}
                    onEnterSelectionMode={() => setBulkMode('selecting')}
                    onExitSelectionMode={closeBulkForm}
                    onSelectAllVisible={() => setSelectedIds(visibleRowIds)}
                    onDeselectAll={() => setSelectedIds([])}
                    previewDangerLabel="Preview bulk steward"
                    previewDangerDisabled={
                      selectedIds.length === 0 || bulk.bulkPreview.isPending || !bulk.bulkFormReady
                    }
                    onPreviewDangerAction={() => void bulk.bulkPreview.mutateAsync()}
                  />
                ) : (
                  <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
                    {showingIgnored ? (
                      <Button
                        size="small"
                        variant="outlined"
                        disabled={filteredRows.length === 0 && selectedIds.length === 0}
                        onClick={() => openBulkWorkflow('restore')}
                        data-testid="cst-bulk-restore-open"
                      >
                        Bring back…
                      </Button>
                    ) : (
                      <>
                        <Button
                          size="small"
                          variant="outlined"
                          disabled={filteredRows.length === 0 && selectedIds.length === 0}
                          onClick={() => openBulkWorkflow('resolve_product')}
                          data-testid="cst-bulk-map-open"
                        >
                          Bulk map…
                        </Button>
                        <Button
                          size="small"
                          variant="outlined"
                          disabled={filteredRows.length === 0 && selectedIds.length === 0}
                          onClick={() => openBulkWorkflow('ignore')}
                          data-testid="cst-bulk-ignore-open"
                        >
                          Bulk ignore…
                        </Button>
                      </>
                    )}
                    <Typography variant="caption" color="text.secondary">
                      {selectedIds.length} selected · Ready {plan.readyPlanCandidateIds.length}
                    </Typography>
                  </Stack>
                )}
                <StewardCandidatesPagination
                  page={candidatesPage.page}
                  pageCount={candidatesPage.pageCount}
                  pageSize={candidatesPage.pageSize}
                  total={candidatesPage.total}
                  skip={candidatesPage.skip}
                  pageItemCount={filteredRows.length}
                  busy={busy}
                  onPageChange={candidatesPage.setPage}
                  onPageSizeChange={candidatesPage.setPageSize}
                />
              </Stack>
            }
            bulkFormSlot={
              bulkMode === 'selecting' && selectedIds.length > 0 ? (
                <CstBulkActionInlineForm
                  bulk={bulk}
                  entityTab={activeTab}
                  onCancel={closeBulkForm}
                  testIds={CST_IMPORT_ENGINE_CONFIG.bulkTestIds}
                />
              ) : null
            }
          />
        }
        drawer={
          effectiveDetailCandidate ? (
            // The drawer chrome sizes itself (40% of the row, min 320px), as in DSI and shipments.
            <CstCandidateStewardDrawer
              candidate={{
                id: effectiveDetailCandidate.id,
                import_job_id: importJobId,
                entity_type: effectiveDetailCandidate.entity_type,
                normalized_key: effectiveDetailCandidate.normalized_key,
                row_count: effectiveDetailCandidate.row_count,
                total_units: effectiveDetailCandidate.total_units,
                total_reported_value: effectiveDetailCandidate.total_reported_value,
                sample_raw_values: effectiveDetailCandidate.sample_raw_values,
                match_reason: effectiveDetailCandidate.match_reason,
                confidence_score: effectiveDetailCandidate.confidence_score,
                status: effectiveDetailCandidate.status,
                plan_class: effectiveDetailCandidate.plan_class,
                ready: effectiveDetailCandidate.ready,
                context: effectiveDetailCandidate.context,
                suggestions: effectiveDetailCandidate.suggestions,
              }}
              entity={activeTab}
              customerId={effectiveDetailCandidate.customerId ?? customerId}
              busy={busy}
              onClose={() => setDetailCandidate(null)}
              onResolve={async (entityId) => {
                await resolveMutation.mutateAsync({
                  candidateId: effectiveDetailCandidate.id,
                  entityId,
                });
                setDetailCandidate(null);
              }}
              onIgnore={async () => {
                await ignoreMutation.mutateAsync(effectiveDetailCandidate.id);
                setDetailCandidate(null);
              }}
              onRestore={async () => {
                await restoreMutation.mutateAsync(effectiveDetailCandidate.id);
                setDetailCandidate(null);
              }}
            />
          ) : (
            <Box sx={{ p: 2 }} data-testid="cst-import-drawer-empty">
              <Typography variant="body2" color="text.secondary">
                Select a token to review evidence and map a master.
              </Typography>
            </Box>
          )
        }
      />

      <StewardBulkSection
        bulk={bulk}
        plan={{
          applyAllConfirmOpen: plan.applyAllConfirmOpen,
          setApplyAllConfirmOpen: plan.setApplyAllConfirmOpen,
          readyPlanCandidateIds: plan.readyPlanCandidateIds,
          applyResolutionPlan: plan.applyResolutionPlan,
        }}
        testIds={CST_IMPORT_ENGINE_CONFIG.bulkTestIds}
        formatProposedLabel={CST_IMPORT_ENGINE_CONFIG.formatBulkProposedLabel}
        formatAliasEvidence={CST_IMPORT_ENGINE_CONFIG.formatBulkAliasEvidence}
        showApplyAllDialog={false}
      />
    </Stack>
  );
}
