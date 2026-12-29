'use client';

import {
  Alert,
  Box,
  Button,
  Chip,
  Checkbox,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  FormControlLabel,
  Stack,
  TextField,
  Typography,
} from '@mui/material';
import { useStewardWriteAccess } from '@/features/shell/stewardAccess';
import { useQuery, useQueryClient, type UseQueryResult } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';

import {
  confidenceBand,
  confidenceBandColor,
  confidenceBandLabel,
} from '@/features/import-steward/confidenceBand';
import { ImportStewardCandidateWorkspace } from '@/features/import-steward/ImportStewardCandidateWorkspace';
import { StewardBulkResultPanel } from '@/features/import-steward/StewardBulkResultPanel';
import { StewardCandidateFilters } from '@/features/import-steward/StewardCandidateFilters';
import { StewardCandidatesPagination } from '@/features/import-steward/StewardCandidatesPagination';
import { StewardEntityTabsBar, type StewardEntityTabCounts } from '@/features/import-steward/StewardEntityTabsBar';
import { StewardPendingButton } from '@/features/import-steward/StewardPendingButton';
import { StewardResolutionPlanToolbar } from '@/features/import-steward/StewardResolutionPlanToolbar';
import { StewardWorkspaceViewportShell } from '@/features/import-steward/StewardWorkspaceViewportShell';
import {
  defaultStewardCandidateFilterState,
  type StewardCandidateFilterState,
} from '@/features/import-steward/stewardCandidateFilterLogic';
import { computeImportStewardSelectionHeaderState } from '@/features/import-steward/importStewardSelectionUtils';
import type { StewardBulkApplyResponse, StewardPlanApplyFeedback } from '@/features/import-steward/stewardEngine.types';
import { useStewardResolutionPlan } from '@/features/import-steward/useStewardResolutionPlan';
import { apiPost, safeDisplayError } from '@/lib/api';

import {
  CporCandidateStewardDrawer,
  cporMatchReason,
  cporSuggestionReason,
  type CporStewardRow,
} from './CporCandidateStewardDrawer';
import {
  fetchCporHistoricalSummary,
  mapCporHistoricalToken,
  mapReviewedCporNames,
} from './cporHistoricalImportApi';
import {
  formatCporEntityTabLabel,
  type CporEntityTabId,
  type CporHistoricalSummary,
  type CporPlanClass,
} from './cporHistoricalSteward.config';
import { useCporImporter } from './cporImporter';
import { CporCaseChecks, CporCaseGroups, CporHeldReasons } from './CporCaseGroups';
import {
  CPOR_CREATE_ACTION,
  CPOR_MAP_ACTION,
  CporBulkActions,
  cporActionsFor,
  cporBulkResultRows,
  cporBulkTitle,
  formatCporAmounts,
  mayMake,
  type CporBulkAction,
  type CporBulkResult,
  type CporBulkRow,
  type CporBulkRun,
} from './CporBulkActions';
import { CporFileAccount, CporIgnoredCasesNote } from './CporFileAccount';
import { CporIgnoredNames, ignoredKey } from './CporIgnoredNames';
import { CporMatchedNames } from './CporMatchedNames';
import { CporNamesExport } from './CporNamesExport';
import { CporVersionBar, versionGroupDetail, type MatchedRows } from './CporProductVersions';
import { CporSharedName } from './CporSharedName';
import { candidateHas, useCporCandidatesPage } from './useCporCandidatesPage';
import { cporRowKey, useCporSaves } from './useCporSaves';

type CporEntityTabCounts = StewardEntityTabCounts<CporEntityTabId>;

const PLAN_CLASS_QUEUES = new Set<string>([
  'ready_to_map',
  'ambiguous_eligible',
  'no_match',
  'needs_review',
]);

function defaultCporFiltersForTab(tab: CporEntityTabId): StewardCandidateFilterState {
  return {
    ...defaultStewardCandidateFilterState(),
    // Not shown here: the tab says which names are listed.
    entity: tab === 'case' ? 'all' : tab,
    party: 'all',
  };
}

function queueToPlanClass(queue: string): CporPlanClass | null {
  if (PLAN_CLASS_QUEUES.has(queue)) return queue as CporPlanClass;
  return null;
}

/** Client search only — plan_class queue chips filter server-side via useCporCandidatesPage. */
function filterCporStewardRows(
  rows: CporStewardRow[],
  filters: StewardCandidateFilterState,
  search: string
): CporStewardRow[] {
  let next = rows;
  // Provisional creation maps the name immediately, removing it from the unresolved queue.
  if (filters.queue === 'provisional') {
    next = [];
  }
  if (!search) return next;
  const needle = search.toLowerCase();
  return next.filter(
    (r) =>
      r.token.toLowerCase().includes(needle) ||
      r.status.toLowerCase().includes(needle) ||
      String(r.plan_class ?? '').toLowerCase().includes(needle) ||
      String(r.match_reason ?? '').toLowerCase().includes(needle) ||
      (r.suggestions ?? []).some((s) => s.label.toLowerCase().includes(needle)) ||
      String(r.row_count).includes(needle) ||
      (r.sample_raw_values ?? []).some((v) => v.toLowerCase().includes(needle)) ||
      (r.case_codes ?? []).some((c) => c.toLowerCase().includes(needle)) ||
      (r.payment_customers ?? []).some((c) => c.toLowerCase().includes(needle))
  );
}

const LIST_CHANGED =
  'The list changed since it was shown, so nothing was applied. It is being refreshed. Check it, then try again.';

function formatCporPlanApplySummary(data: Record<string, unknown>): StewardPlanApplyFeedback {
  if (data.list_changed) return { severity: 'warning', message: LIST_CHANGED };
  const applied = Number(data.applied ?? 0);
  const failed = Number(data.failed ?? 0);
  const skipped = Number(data.skipped_not_ready ?? 0);
  const problems = Array.isArray(data.results)
    ? data.results
        .filter((r) => r.status !== 'applied')
        .map((r) => `#${r.candidate_id} ${String(r.detail ?? r.status).replace(/_/g, ' ')}`)
    : [];
  return {
    severity: applied && !failed && !skipped ? 'success' : 'warning',
    message: `Applied ${applied} mappings, skipped ${skipped}, failed ${failed}. ${problems.join(' · ')}`,
  };
}

const formatCporPlanApplyError = (err: unknown): StewardPlanApplyFeedback => ({
  severity: 'warning',
  message: safeDisplayError(err),
});

type MappingPreview = {
  /** Of the list these rows were shown in. */
  revision?: string;
  mode: 'all' | 'selected' | 'review';
  jobId?: number;
  checked?: number[];
  rememberName?: boolean;
  rows: Array<{
    id: number;
    entity: string;
    token: string;
    rowCount: number;
    target: string;
    targetId: number;
    reason: string;
    /** The name this row belongs to, when only some of its rows are ready. */
    parentId?: number;
    detail?: string;
    /** Medium names can be ticked together. */
    medium?: boolean;
  }>;
};

/** The rows of one earlier product choice. The name itself can also be open, with a lock of its own. */
const previousKey = (p: { token: string; product_id: number }) => `previous:${p.product_id}:${p.token.trim()}`;

function cporPlanSummaryChips(summary: Record<string, unknown>) {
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

/** Always takes its place, so the list does not move when a refresh starts or ends. */
function UpdatingNote({ updating }: { updating: boolean }) {
  return (
    <Stack direction="row" spacing={0.75} alignItems="center" role="status" sx={{ minHeight: 24, minWidth: 96 }}>
      {updating ? (
        <>
          <CircularProgress size={14} aria-hidden />
          <Typography variant="caption" color="text.secondary" data-testid="cpor-resolution-plan-refreshing">
            Updating…
          </Typography>
        </>
      ) : null}
    </Stack>
  );
}

function ConfidenceBandCell({ row }: { row: CporStewardRow }) {
  const score = row.confidence_score;
  const band = row.confidence_band ?? confidenceBand(score);
  if (band == null) {
    return (
      <Typography variant="body2" color="text.secondary" data-testid="cpor-historical-confidence-empty">
        No assessment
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
        data-testid="cpor-historical-confidence-band"
      />
      {score != null ? (
        <Typography variant="caption" color="text.secondary">{score.toFixed(2)}</Typography>
      ) : null}
    </Stack>
  );
}

function formatNullableNumber(n: number | null | undefined): string {
  if (n == null || Number.isNaN(Number(n))) return '—';
  return String(n);
}

export function CporHistoricalImportJobResolutionSection(
  props: Pick<CporMatchingWorkspaceProps, 'importJobId' | 'pipelineRunning' | 'onInvalidate' | 'onAsyncPipelineStarted'>
) {
  return (
    <CporMatchingWorkspace
      key={props.importJobId}
      {...props}
      about={(summary) => (
        <Alert severity="info" data-testid="cpor-historical-steward-case-counts">
          <CporCaseGroups summary={summary} />
          <CporHeldReasons summary={summary} />
          <CporCaseChecks title="Loaded cases that need a check" groups={summary.loaded_checks} />
          <CporCaseChecks title="Ready cases: what to know before you apply" groups={summary.ready_checks} />
          <CporIgnoredCasesNote ignored={summary.ignored} />
          <CporFileAccount account={summary.file_account} />
        </Alert>
      )}
    />
  );
}

/** "3 Jan 2026 to 9 Feb 2026", for the period a payment is about. */
function periodOf(start?: string | null, end?: string | null): string | null {
  const day = (iso: string) =>
    new Date(`${iso}T00:00:00`).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' });
  const days = [...new Set([start, end].filter((d): d is string => Boolean(d)))].map(day);
  return days.join(' to ') || null;
}

/** Create and ignore for the one name that is open. */
export function CporDrawerActions({
  importJobId, entity, row, initialAction, mayCreate, busy, caseChannels, onRun,
}: {
  importJobId: number;
  entity: CporEntityTabId;
  row: CporBulkRow;
  initialAction: CporBulkAction | null;
  mayCreate: boolean;
  busy: boolean;
  caseChannels?: string[];
  onRun: (run: CporBulkRun) => void;
}) {
  const [action, setAction] = useState(initialAction);
  const form = useRef<HTMLDivElement | null>(null);
  const rows = useMemo(() => [row], [row]);
  useEffect(() => {
    // Opened from the list for this action: show it, not the suggestions above it.
    if (initialAction) form.current?.scrollIntoView?.({ block: 'nearest' });
  }, [initialAction]);
  const create = mayMake(entity, mayCreate) ? CPOR_CREATE_ACTION[entity] : null;
  return (
    <Stack spacing={1} ref={form} data-testid="cpor-drawer-actions">
      <Typography variant="subtitle2">Not in the list, or not needed?</Typography>
      <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap>
        {create ? (
          <Button size="small" variant="outlined" disabled={busy} onClick={() => setAction(create)}>
            {entity === 'case' ? 'New case on apply…' : `Create provisional ${entity}…`}
          </Button>
        ) : null}
        <Button size="small" variant="outlined" disabled={busy} onClick={() => setAction('ignore')}>
          Ignore…
        </Button>
      </Stack>
      {action && !busy ? (
        <CporBulkActions
          importJobId={importJobId}
          entity={entity}
          rows={rows}
          actions={cporActionsFor(entity, mayCreate)}
          initialAction={action}
          mayCreate={mayCreate}
          caseChannels={caseChannels}
          onRun={onRun}
          onClose={() => setAction(null)}
        />
      ) : null}
    </Stack>
  );
}

type CporMatchingWorkspaceProps = {
  importJobId: number | null;
  pipelineRunning?: boolean;
  onInvalidate?: () => void;
  onAsyncPipelineStarted?: (args: { importJobId: number; taskId?: string | null }) => void;
  /** What the file comes to: above the names. */
  about: (summary: CporHistoricalSummary) => ReactNode;
  /** A case code to open the Cases tab on. */
  focusCode?: string | null;
};

/** The matching screen of a CPOR job. The importer context says which import: cases or payments. */
export function CporMatchingWorkspace({
  importJobId,
  pipelineRunning = false,
  onInvalidate: onInvalidateProp,
  onAsyncPipelineStarted,
  about,
  focusCode = null,
}: CporMatchingWorkspaceProps) {
  const importer = useCporImporter();
  const { payments, steward, tabs } = importer;
  const qc = useQueryClient();
  const access = useStewardWriteAccess();
  const [activeTab, setActiveTab] = useState<CporEntityTabId>(focusCode ? 'case' : tabs[0]!.id);
  const [activeFilters, setActiveFilters] = useState<StewardCandidateFilterState>(() =>
    defaultCporFiltersForTab(activeTab)
  );
  const [searchInput, setSearchInput] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  /** The action form for the ticked names. Every other action stays where it is meanwhile. */
  const [bulkAction, setBulkAction] = useState<CporBulkAction | null>(null);
  const [drawerAction, setDrawerAction] = useState<CporBulkAction | null>(null);
  /** One product for all rows of a shared name: shown with what it means before it is saved. */
  const [oneForAll, setOneForAll] = useState<{ row: CporBulkRow; productId: number } | null>(null);
  const [bulkResults, setBulkResults] = useState<Array<{ id: number; results: CporBulkResult[] }>>([]);
  const resultId = useRef(0);
  const [preview, setPreview] = useState<MappingPreview | null>(null);
  const [detailCandidate, setDetailCandidate] = useState<CporStewardRow | null>(null);
  const [planApplySummary, setPlanApplySummary] = useState<StewardPlanApplyFeedback | null>(null);
  const workspaceToolbarRef = useRef<HTMLDivElement | null>(null);

  const tabbedMode = importJobId != null;
  const planClassFilter = queueToPlanClass(activeFilters.queue);

  useEffect(() => {
    const t = window.setTimeout(() => setDebouncedSearch(searchInput.trim()), 300);
    return () => window.clearTimeout(t);
  }, [searchInput]);

  const onInvalidate = useCallback(() => {
    if (importJobId == null) return;
    importer.engine.invalidateStewardQueries(qc, importJobId);
    onInvalidateProp?.();
  }, [importJobId, importer, onInvalidateProp, qc]);

  const summaryQuery = useQuery({
    queryKey: steward.summaryQueryKey(importJobId ?? 0),
    enabled: tabbedMode,
    queryFn: ({ signal }) => fetchCporHistoricalSummary(importJobId!, signal, importer.id),
  });

  const candidatesPage = useCporCandidatesPage(
    importJobId ?? 0,
    activeTab,
    planClassFilter,
    {
      enabled: tabbedMode, summary: summaryQuery.data, summaryReadAt: summaryQuery.dataUpdatedAt,
      waiting: !summaryQuery.data && !summaryQuery.isError,
      search: debouncedSearch,
    }
  );
  // Until the page of a new list is there, the rows shown are still the ones of the list before.
  const saves = useCporSaves(importJobId, candidatesPage.isEarlierList ? 0 : summaryQuery.dataUpdatedAt);

  const stewardRows: CporStewardRow[] = useMemo(
    () =>
      candidatesPage.candidates.map((c) => ({
        id: c.id,
        entity_type: c.entity,
        normalized_key: c.token,
        token: c.token,
        row_count: c.row_count,
        total_units: c.total_units ?? null,
        total_reported_value: c.total_reported_value ?? null,
        sample_raw_values: c.sample_raw_values ?? [],
        case_codes: c.case_codes ?? [],
        amounts: c.amounts,
        payment_customers: c.payment_customers,
        window: periodOf(c.window_start, c.window_end),
        promotion_type_raw: c.promotion_type_raw,
        status: c.status,
        match_reason: c.match_reason ?? null,
        confidence_band: c.confidence_band,
        // Identifier equality is not confidence that one of several variants is correct.
        confidence_score: c.plan_class === 'ready_to_map' && c.suggestions?.length === 1
          ? c.confidence ?? null : null,
        context: null,
        plan_class: (c.plan_class as CporPlanClass | null | undefined) ?? null,
        suggestions: c.suggestions ?? [],
        version_groups: c.version_groups,
      })),
    [candidatesPage.candidates]
  );

  const openRows = stewardRows.filter((r) => !saves.isHidden(cporRowKey(activeTab, r.token)));
  const filteredRows = filterCporStewardRows(openRows, activeFilters, debouncedSearch);
  const openTotal = Math.max(0, candidatesPage.total - (stewardRows.length - openRows.length));

  const planData = summaryQuery.data?.plan;
  const planQuery = { ...summaryQuery, data: planData } as UseQueryResult<Record<string, unknown>>;

  const plan = useStewardResolutionPlan({
    importJobId: importJobId ?? 0,
    candidates: stewardRows,
    jobScoped: true,
    planQuery,
    buildApplyBody: ({ candidateIds }) => {
      // Pin the targets that were actually displayed, even if the plan changes during apply.
      if (!preview) throw new Error('Preview the plan first.');
      return {
        candidate_ids: candidateIds,
        expected_targets: Object.fromEntries(preview.rows.map((row) => [row.id, row.targetId])),
        expected_rows: Object.fromEntries(
          preview.rows.filter((row) => row.parentId != null).map((row) => [row.id, row.rowCount])
        ),
        revision: preview.revision,
      };
    },
    // The hook already reads the list again after apply.
    onInvalidate: () => onInvalidateProp?.(),
    onAsyncPipelineStarted,
    setSelectedIds,
    setPlanApplySummary,
    config: importer.engine,
    formatPlanApplySummary: formatCporPlanApplySummary,
    formatPlanApplyError: formatCporPlanApplyError,
  });

  const counts: CporEntityTabCounts = useMemo(() => {
    const unresolved = summaryQuery.data?.unresolved_counts;
    const fromCandidates = candidatesPage.counts;
    const next = {} as CporEntityTabCounts;
    for (const { id } of tabs) {
      const n = unresolved?.[id] ?? fromCandidates?.[id] ?? null;
      const classes = summaryQuery.data?.plan_class_counts?.[id] ?? candidatesPage.planClassCounts?.[id];
      const ready = classes?.ready_to_map ?? 0;
      next[id] = { total: n, ready, needsWork: n == null ? null : Math.max(0, n - ready) };
    }
    return next;
  }, [tabs, summaryQuery.data, candidatesPage.counts, candidatesPage.planClassCounts]);

  const planClassCountsForTab = useMemo(() => {
    const fromSummary = summaryQuery.data?.plan_class_counts?.[activeTab];
    const fromCandidates = candidatesPage.planClassCounts?.[activeTab];
    return fromSummary ?? fromCandidates ?? {};
  }, [activeTab, summaryQuery.data?.plan_class_counts, candidatesPage.planClassCounts]);

  const productMatchStatusCounts = useMemo(
    () => ({
      no_match: planClassCountsForTab.no_match,
      ambiguous_eligible: planClassCountsForTab.ambiguous_eligible,
    }),
    [planClassCountsForTab]
  );

  useEffect(() => {
    setPreview(null);
    setDetailCandidate(null);
    setSelectedIds([]);
    setBulkAction(null);
    const search = activeTab === 'case' ? focusCode ?? '' : '';
    setSearchInput(search);
    setDebouncedSearch(search);
    setActiveFilters(defaultCporFiltersForTab(activeTab));
  }, [importJobId, activeTab, focusCode]);

  useEffect(() => {
    setDetailCandidate(null);
    setSelectedIds([]);
    setBulkAction(null);
  }, [candidatesPage.page, candidatesPage.pageSize, planClassFilter, debouncedSearch]);

  const selectedIdSet = useMemo(() => new Set(selectedIds), [selectedIds]);
  const visibleRowIds = filteredRows.map((r) => r.id);
  const selectionHeader = computeImportStewardSelectionHeaderState(visibleRowIds, selectedIdSet);

  const workspaceSelection = {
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
  };

  const effectiveDetailCandidate = (() => {
    if (detailCandidate == null) return null;
    if (detailCandidate.previous) {
      return activeTab === 'product' && summaryQuery.data?.id === importJobId &&
        summaryQuery.data.previous_products?.some((p) => p.id === detailCandidate.id &&
          p.product_id === detailCandidate.previous?.product_id && p.row_count === detailCandidate.row_count)
        ? detailCandidate : null;
    }
    return filteredRows.find((c) => c.id === detailCandidate.id) ?? null;
  })();

  const lockOf = (row: { token: string }) => saves.lockLabel(cporRowKey(activeTab, row.token));

  /** Close what was open for these names and save. The rest of the list stays usable meanwhile.
   *  ``partial``: some rows stay open, so an open drawer stays for them. */
  const saveNames = (tokens: string[], send: () => Promise<unknown>, partial = false) => {
    const names = new Set(tokens);
    const ids = new Set(stewardRows.filter((r) => names.has(r.token)).map((r) => r.id));
    if (!partial) setDetailCandidate(null);
    setSelectedIds((prev) => prev.filter((id) => !ids.has(id)));
    void saves
      .save(tokens.map((token) => ({ key: cporRowKey(activeTab, token), label: token, partial })), send)
      .then((saved) => { if (saved) onInvalidateProp?.(); });
  };

  const openDrawer = (row: CporStewardRow, action: CporBulkAction | null = null) => {
    setDrawerAction(action);
    setDetailCandidate(row);
  };

  /** Create, ignore, bring back or bulk map: only its names lock, and what was skipped stays in the list. */
  const runBulk = (run: CporBulkRun & { entity?: CporEntityTabId }) => {
    const restoring = run.action === 'restore';
    const keyOf = (r: CporBulkRow & { entity?: string }) =>
      restoring ? ignoredKey({ entity: r.entity ?? '', token: r.token }) : cporRowKey(run.entity ?? activeTab, r.token);
    const ids = new Set(run.rows.map((r) => r.id));
    setDetailCandidate(null);
    if (!restoring) setSelectedIds((prev) => prev.filter((id) => !ids.has(id)));
    let results: CporBulkResult[] = [];
    void saves
      .save(run.rows.map((r) => ({ key: keyOf(r), label: r.token })), async () => {
        results = (await run.send()).results as unknown as CporBulkResult[];
        const done = new Set(results.filter((r) => r.ok).map((r) => r.candidate_id));
        return { stillOpen: run.rows.filter((r) => !done.has(r.id)).map(keyOf) };
      })
      .then((saved) => {
        if (!saved) return;
        resultId.current += 1;
        const id = resultId.current;
        setBulkResults((prev) => [{ id, results }, ...prev].slice(0, 5));
        onInvalidateProp?.();
      });
  };

  /** Names that were skipped because the record exists: map them to it. */
  const mapToExisting = (resultKey: number, items: CporBulkResult[]) => {
    if (importJobId == null || !items.length) return;
    const entity = items[0]!.entity_type;
    const action = CPOR_CREATE_ACTION[entity];
    if (!action) return;
    const taken = new Set(items.map((r) => r.candidate_id));
    setBulkResults((prev) => prev
      .map((b) => (b.id === resultKey ? { ...b, results: b.results.filter((r) => !taken.has(r.candidate_id)) } : b))
      .filter((b) => b.results.length));
    runBulk({
      action,
      entity,
      rows: items.map((r) => ({ id: r.candidate_id, token: r.token, row_count: r.row_count })),
      send: () => apiPost<StewardBulkApplyResponse>(importer.bulk.bulkApplyPath(importJobId), {
        action,
        ...(entity === 'case' ? { case_channel: caseChannels[0] } : {}),
        candidate_ids: [...taken],
        map_existing: Object.fromEntries(items.map((r) => [r.candidate_id, r.existing!.id])),
        expected_rows: Object.fromEntries(items.map((r) => [r.candidate_id, r.row_count])),
      }),
    });
  };

  const mapName = (args: {
    token: string; dimId: number; rememberName?: boolean; previous?: CporStewardRow['previous'];
  }) => {
    if (importJobId == null) return;
    const entity = activeTab;
    const { token, dimId, previous } = args;
    if (previous) {
      setDetailCandidate(null);
      void saves.save([{ key: previousKey(previous), label: token }], () => mapCporHistoricalToken({
        jobId: importJobId, entity, token, dimId,
        previousProduct: { product_id: previous.product_id, row_count: previous.row_count },
      }));
      return;
    }
    if (payments) {
      const row = stewardRows.find((r) => r.token === token);
      if (!row) return;
      const action = CPOR_MAP_ACTION[entity];
      runBulk({
        action,
        rows: [row],
        send: () => apiPost<StewardBulkApplyResponse>(importer.bulk.bulkApplyPath(importJobId), {
          action, candidate_ids: [row.id], [`${entity}_id`]: dimId, expected_rows: { [row.id]: row.row_count },
          ...(args.rememberName ? { remember_name: true } : {}),
        }),
      });
      return;
    }
    saveNames([token], () => mapCporHistoricalToken({
      jobId: importJobId, entity, token, dimId,
      ...(args.rememberName ? { rememberName: true } : {}),
    }));
  };

  /** Medium groups a person confirmed: a name leaves the list when none of its rows stay open. */
  const versionsChanged = (matched: MatchedRows[] = []) => {
    const done = new Map<string, number>();
    for (const g of matched) done.set(g.token, (done.get(g.token) ?? 0) + g.row_count);
    const known = summaryQuery.data?.candidate_snapshot?.product ?? candidatesPage.candidates;
    const total = new Map(known.map((c) => [c.token, c.row_count]));
    void saves.save([...done].map(([token, rows]) => ({
      key: cporRowKey('product', token), label: token, partial: total.get(token) !== rows,
    })), async () => undefined);
  };

  /** Only an apply or a pipeline run holds the whole list: it writes many rows of it. */
  const jobBusy = pipelineRunning || plan.applyResolutionPlan.isPending;
  const updating = saves.refreshDue || summaryQuery.isFetching || candidatesPage.query.isFetching;
  /** Actions on the whole list wait for a current one. */
  const listNotCurrent = jobBusy || updating || saves.saving;

  const candidatesLoading =
    candidatesPage.query.isLoading ||
    ((!summaryQuery.data && !summaryQuery.isError) ||
      (candidatesPage.query.isFetching && stewardRows.length === 0));

  // A name being saved can stay selected, but no second action takes it.
  const freeRows = filteredRows.filter((r) => lockOf(r) == null);
  const selectedFree = freeRows.filter((r) => selectedIdSet.has(r.id));

  const mayCreate = access.known && access.allowed;
  const actions = cporActionsFor(activeTab, mayCreate);
  const createAction = mayMake(activeTab, mayCreate) ? CPOR_CREATE_ACTION[activeTab] : null;
  const caseChannels = summaryQuery.data?.case_channels ?? [];
  const ignoredNames = (summaryQuery.data?.ignored?.names ?? []).filter((n) => !saves.isHidden(ignoredKey(n)));

  const readyRows = useMemo(() => plan.readyPlanCandidateIds.flatMap((id) => {
    const row = plan.planByCandidateId.get(id);
    if (!row || !row.suggested_target_id || !row.suggested_target_label) return [];
    return [{
      id,
      entity: String(row.entity),
      token: String(row.token),
      rowCount: Number(row.row_count),
      target: String(row.suggested_target_label),
      targetId: Number(row.suggested_target_id),
      ...(row.parent_candidate_id == null ? { reason: cporMatchReason(String(row.reason ?? '')) } : {
        reason: String(row.reason ?? ''),
        parentId: Number(row.parent_candidate_id),
        detail: versionGroupDetail({
          row_count: Number(row.row_count),
          case_codes: (row.case_codes as string[] | undefined) ?? [],
          from: (row.from as string | null) ?? null,
          to: (row.to as string | null) ?? null,
        }),
      }),
    }];
  }), [plan.readyPlanCandidateIds, plan.planByCandidateId]);
  // A shared name is ready in parts: selecting the name selects its ready rows.
  const nameOf = (r: { id: number; parentId?: number }) => r.parentId ?? r.id;
  const readyNames = new Set(readyRows.map(nameOf));
  const selectedReady = readyRows.filter((r) => selectedIdSet.has(nameOf(r)) && visibleRowIds.includes(nameOf(r)));
  const planBlocked = listNotCurrent || summaryQuery.isError || candidatesPage.query.isError ||
    planData !== plan.resolutionPlan;
  const planTarget = (id: number) => {
    const target = plan.planByCandidateId.get(id);
    return target?.ready && typeof target.suggested_target_label === 'string'
      ? target.suggested_target_label
      : undefined;
  };

  // Payments: every open name of the tab, so all Medium ones are reviewed in one go. Cases: this page.
  const wholeTab = payments ? summaryQuery.data?.candidate_snapshot?.[activeTab] : undefined;
  const reviewable = wholeTab
    ? wholeTab.filter((c) => {
      const key = cporRowKey(activeTab, c.token);
      return !saves.isHidden(key) && saves.lockLabel(key) == null &&
        (!debouncedSearch || candidateHas(c, debouncedSearch.toLowerCase()));
    })
    : freeRows;
  const partyTab = activeTab === 'customer' || activeTab === 'distributor';
  const reviewRows = reviewable.flatMap((row) => {
    const top = row.suggestions?.[0];
    if (!top || !row.token.trim() || row.token.length > 256 || row.plan_class !== 'needs_review' || !partyTab ||
        (selectedIds.length && !selectedIdSet.has(row.id))) return [];
    return [{
      id: row.id, entity: activeTab, token: row.token, rowCount: row.row_count,
      target: top.label, targetId: top.dim_id, reason: [cporSuggestionReason(top), top.support].filter(Boolean).join(' · '),
      medium: row.confidence_band === 'medium',
    }];
  }).sort((a, b) => (payments ? Number(b.medium) - Number(a.medium) : 0));
  const mediumRows = payments ? reviewRows.filter((r) => r.medium) : [];
  const checkedRows = preview?.rows.filter((r) => preview.checked?.includes(r.id)) ?? [];
  const mediumOfPreview = preview?.rows.filter((r) => r.medium).slice(0, 100).map((r) => r.id) ?? [];

  const confirmPreview = async () => {
    if (!preview || !preview.rows.length || importJobId == null) return;
    if (preview.mode === 'review') {
      const entity = activeTab;
      const jobId = importJobId;
      if (!checkedRows.length || checkedRows.length > 100 || (entity !== 'customer' && entity !== 'distributor') ||
          preview.jobId !== jobId || checkedRows.some((r) => r.entity !== entity)) return;
      const { rememberName } = preview;
      saveNames(checkedRows.map((r) => r.token), () => mapReviewedCporNames({
        jobId, entity, rememberName, importer: importer.id,
        reviewed: checkedRows.map((r) => ({ token: r.token, dim_id: r.targetId, row_count: r.rowCount })),
      }));
      setPreview(null);
    } else {
      try {
        await plan.applyResolutionPlan.mutateAsync(preview.rows.map((r) => r.id));
      } catch {
        // The plan message above the list says why.
      } finally {
        setPreview(null);
      }
    }
  };

  const planSummary =
    plan.resolutionPlan?.summary && typeof plan.resolutionPlan.summary === 'object'
      ? (plan.resolutionPlan.summary as Record<string, unknown>)
      : null;

  if (importJobId == null) {
    return (
      <Alert severity="info" data-testid={`${importer.testIdPrefix}-import-job-resolution-section`}>
        Upload and validate a workbook first. The names to match then show here.
      </Alert>
    );
  }

  const sharedOpen = Boolean(effectiveDetailCandidate?.version_groups?.length && !effectiveDetailCandidate.previous);
  // A shared name whose suggestions were just saved is ready for its other rows at once.
  const nameLock = effectiveDetailCandidate ? lockOf(effectiveDetailCandidate) : null;
  const drawerBusy = jobBusy || (effectiveDetailCandidate != null &&
    (effectiveDetailCandidate.previous
      ? saves.lockLabel(previousKey(effectiveDetailCandidate.previous))
      : sharedOpen && !saves.isSaving(cporRowKey(activeTab, effectiveDetailCandidate.token)) ? null : nameLock) != null);
  const previousProducts = (summaryQuery.data?.previous_products ?? []).filter(
    (p) => !saves.isHidden(previousKey(p))
  );
  const drawer =
    effectiveDetailCandidate != null ? (
      <CporCandidateStewardDrawer
        key={effectiveDetailCandidate.id}
        candidate={effectiveDetailCandidate}
        planTarget={planTarget(effectiveDetailCandidate.id)}
        onMapShared={sharedOpen ? (productId) => setOneForAll({ row: effectiveDetailCandidate, productId }) : undefined}
        sharedName={sharedOpen ? (
          <CporSharedName
            importJobId={importJobId}
            token={effectiveDetailCandidate.token}
            listReadAt={summaryQuery.dataUpdatedAt}
            busy={drawerBusy}
            onSave={(whole, send) => saveNames([effectiveDetailCandidate.token], send, !whole)}
            onUseForAll={(productId) => setOneForAll({ row: effectiveDetailCandidate, productId })}
          />
        ) : undefined}
        otherActions={effectiveDetailCandidate.previous ? null : (
          <CporDrawerActions
            key={drawerAction ?? 'none'}
            importJobId={importJobId}
            entity={activeTab}
            row={effectiveDetailCandidate}
            initialAction={drawerAction}
            mayCreate={mayCreate}
            caseChannels={caseChannels}
            busy={drawerBusy}
            onRun={runBulk}
          />
        )}
        entity={activeTab}
        busy={drawerBusy}
        onClose={() => setDetailCandidate(null)}
        onMap={async ({ token, dimId, rememberName }) => {
          mapName({ token, dimId, rememberName, previous: effectiveDetailCandidate.previous });
        }}
      />
    ) : null;

  return (
    <Stack spacing={2} data-testid={`${importer.testIdPrefix}-import-job-resolution-section`}>
      {summaryQuery.data ? about(summaryQuery.data) : null}

      {activeTab === 'product' && previousProducts.length ? (
        <Alert severity="warning">
          Earlier product choices lack an exact identifier or a recorded confirmation.
          Confirm the current product or choose a replacement before applying these cases.
          <Stack direction="row" flexWrap="wrap">
            {previousProducts.map((p) => (
              <Button key={`${p.id}-${p.product_id}`} disabled={jobBusy || summaryQuery.isError || saves.lockLabel(previousKey(p)) != null}
                onClick={() => openDrawer({
                  id: p.id, token: p.token, entity_type: 'product', normalized_key: p.token,
                  row_count: p.row_count, status: 'unresolved', plan_class: 'needs_review',
                  previous: p, case_codes: p.case_codes, confidence_score: null, context: null,
                  match_reason: 'Confirm or replace the previous product for these rows',
                  total_units: null, total_reported_value: null, sample_raw_values: [],
                  suggestions: [{ dim_id: p.product_id, label: p.label, reason: 'Previous choice', score: 0 }],
                })}>
                {saves.lockLabel(previousKey(p)) ?? 'Review'} {p.token} ({p.row_count} rows)
              </Button>
            ))}
          </Stack>
        </Alert>
      ) : null}

      <Typography variant="caption" color="text.secondary">
        {payments
          ? activeTab === 'case'
            ? 'High: exactly one case has this code, or an exact part of a combined code. Low: more than one case fits, ' +
              'and you choose. No suggestion: no case has this code. The payment still loads and can be linked later.'
            : 'High: one record has exactly this name, or it was approved for it in another import. It is part of Apply ' +
              'all ready. Medium: one record leads, but a person confirms it. Low: only the spelling is similar.'
          : 'High: one product clearly fits, and it is part of Apply all ready. Medium: one product leads, but a person ' +
            'confirms it. Low: the history is thin, close or missing. A name shows the level most of its rows have.'}
      </Typography>

      {activeTab === 'product' && summaryQuery.data ? (
        <CporVersionBar
          importJobId={importJobId}
          summary={summaryQuery.data}
          busy={listNotCurrent || summaryQuery.isError}
          onChanged={versionsChanged}
        />
      ) : null}

      <CporIgnoredNames
        importJobId={importJobId}
        names={ignoredNames}
        busy={jobBusy}
        mayCreate={mayCreate}
        lockLabel={saves.lockLabel}
        onRun={runBulk}
      />

      <CporMatchedNames
        importJobId={importJobId}
        listReadAt={summaryQuery.dataUpdatedAt}
        busy={jobBusy}
        mayForget={mayCreate}
        lockLabel={saves.lockLabel}
        onSave={(targets, send) => {
          void saves.save(targets, send).then((saved) => { if (saved) onInvalidateProp?.(); });
        }}
      />

      {oneForAll ? (
        <CporBulkActions
          key={`${oneForAll.row.id}-${oneForAll.productId}`}
          importJobId={importJobId}
          entity="product"
          rows={[oneForAll.row]}
          actions={['resolve_product']}
          initialAction="resolve_product"
          mayCreate={mayCreate}
          previewAtOnce
          productId={oneForAll.productId}
          onRun={runBulk}
          onClose={() => setOneForAll(null)}
        />
      ) : null}

      {bulkResults.map(({ id, results }) => {
        const existing = results.filter((r) => !r.ok && r.existing);
        return (
          <StewardBulkResultPanel
            key={id}
            testId="cpor-bulk-result"
            title={cporBulkTitle(results)}
            rows={cporBulkResultRows(results, results[0] && mayMake(results[0].entity_type, mayCreate) ? (r) => mapToExisting(id, [r]) : null)}
            onClose={() => setBulkResults((prev) => prev.filter((b) => b.id !== id))}
            actionForAll={existing[0] && mayMake(existing[0].entity_type, mayCreate) && existing.length > 1 ? (
              <Button size="small" disabled={jobBusy} onClick={() => mapToExisting(id, existing)}>
                Map all {existing.length} to the existing records
              </Button>
            ) : null}
          />
        );
      })}

      {planApplySummary ? (
        <Alert severity={planApplySummary.severity} onClose={() => setPlanApplySummary(null)}>
          {planApplySummary.message}
        </Alert>
      ) : null}

      {summaryQuery.isError || candidatesPage.query.isError ? (
        <Alert severity="error">
          {safeDisplayError(summaryQuery.error ?? candidatesPage.query.error)}
        </Alert>
      ) : null}
      <StewardResolutionPlanToolbar
        plan={{
          candidatesCount: Number(planSummary?.total ?? 0),
          readyCount: readyRows.length,
          // The note next to the counts says when it updates. A message here would move the list.
          suggestionsQuery: { ...plan.suggestionsQuery, isFetching: false, isError: false } as typeof plan.suggestionsQuery,
        }}
        testIds={importer.engine.planToolbarTestIds}
        copy={importer.engine.planToolbarCopy}
        refreshDisabled={listNotCurrent}
        onApplyAllReady={() => setPreview({ mode: 'all', rows: readyRows, revision: summaryQuery.data?.revision })}
        applyAllPending={plan.applyResolutionPlan.isPending}
        applyAllDisabled={!readyRows.length || planBlocked}
        applyAllLabel={`Apply all ready across job (${readyRows.length})`}
        applyAllTestId="cpor-resolution-plan-apply-all"
        summaryChipsSlot={
          <>
            {planSummary ? cporPlanSummaryChips(planSummary) : null}
            <UpdatingNote updating={updating} />
          </>
        }
      />

      <Dialog
        open={preview != null}
        onClose={() => !plan.applyResolutionPlan.isPending && setPreview(null)}
        maxWidth="md"
        fullWidth
        data-testid="cpor-resolution-plan-apply-all-dialog"
      >
        <DialogTitle>
          {preview?.mode === 'review' ? 'Review suggested mappings' :
            preview?.mode === 'all' ? 'Review all ready mappings across this job' :
            'Review selected ready mappings'}
        </DialogTitle>
        <DialogContent dividers>
          <Typography variant="body2">
            {preview?.mode === 'review'
              ? 'Tick only the pairs you confirm. Each name maps to its own master in this job. Leave uncertain names unchecked. Up to 100 at a time.'
              : `${preview?.rows.length} mappings will update staged rows only. ${payments ? 'Payments' : 'Cases'} are applied separately.`}
          </Typography>
          {preview?.mode === 'review' && mayCreate && (
            <FormControlLabel
              control={<Checkbox checked={preview.rememberName ?? false} disabled={jobBusy}
                onChange={(_, rememberName) => setPreview({ ...preview, rememberName })} />}
              label={`Remember confirmed ${activeTab}s for future imports from this source`}
            />
          )}
          {preview?.mode === 'review' && preview.rows.some((r) => r.medium) && payments ? (
            <Box>
              <FormControlLabel
                control={(
                  <Checkbox
                    disabled={jobBusy}
                    checked={mediumOfPreview.every((id) => preview.checked?.includes(id))}
                    onChange={(_, on) => setPreview((prev) => prev && ({
                      ...prev,
                      checked: on
                        ? [...new Set([...mediumOfPreview, ...(prev.checked ?? [])])].slice(0, 100)
                        : prev.checked?.filter((id) => !mediumOfPreview.includes(id)),
                    }))}
                    data-testid="cpor-review-tick-medium"
                  />
                )}
                label={`Tick all ${mediumOfPreview.length} Medium names`}
              />
            </Box>
          ) : null}
          {preview?.rows.map((row) => (
            <Box key={row.id} sx={{ borderTop: 1, borderColor: 'divider', py: 1, overflowWrap: 'anywhere' }}>
              <Typography variant="body2">
                {preview.mode === 'review' && (
                  <Checkbox
                    checked={preview.checked?.includes(row.id) ?? false}
                    disabled={jobBusy || (checkedRows.length >= 100 && !preview.checked?.includes(row.id))}
                    inputProps={{ 'aria-label': `Confirm ${row.token} to ${row.target}` }}
                    onChange={(_, checked) => setPreview((prev) => prev && ({
                      ...prev, checked: checked ? [...(prev.checked ?? []), row.id] :
                        prev.checked?.filter((id) => id !== row.id),
                    }))}
                  />
                )}
                {row.token} → <strong>{row.target}</strong>
              </Typography>
              <Typography variant="caption" color="text.secondary">
                {row.medium && payments ? 'Medium · ' : ''}{row.entity} · {row.detail ?? `${row.rowCount} rows`}
                {payments ? '' : ` · Master #${row.targetId}`} · {row.reason}
              </Typography>
            </Box>
          ))}
        </DialogContent>
        <DialogActions>
          <Button disabled={plan.applyResolutionPlan.isPending}
            onClick={() => setPreview(null)}>Cancel</Button>
          <StewardPendingButton
            variant="contained"
            pending={plan.applyResolutionPlan.isPending}
            pendingLabel="Applying…"
            disabled={preview?.mode === 'review' ? jobBusy || !checkedRows.length ||
              preview.jobId !== importJobId || summaryQuery.isError || candidatesPage.query.isError :
              planBlocked}
            onClick={() => void confirmPreview()}
            data-testid="cpor-resolution-plan-apply-all-confirm"
          >
            {preview?.mode === 'review' ? `Map confirmed (${checkedRows.length})` :
              preview?.mode === 'all' ? 'Apply all ready' : 'Apply selected'}
          </StewardPendingButton>
        </DialogActions>
      </Dialog>

      <StewardWorkspaceViewportShell
        bordered
        rootTestId="cpor-historical-steward-workspace-viewport-shell"
        left={
          <Box sx={{ flex: 1, minHeight: 0, minWidth: 0, display: 'flex', flexDirection: 'column' }}>
            <ImportStewardCandidateWorkspace
              embedded
              keepTableWhenFilterEmpty
              rootTestId="cpor-historical-steward-candidate-workspace"
              listDomainId={steward.listDomainId}
              importJobId={importJobId}
              copy={planClassFilter ? {
                ...steward.listShellCopy,
                emptyOpenListMessage: 'No names match this queue. Clear filters to see all open names.',
              } : steward.listShellCopy}
              openRows={openRows}
              filteredRows={filteredRows}
              isLoading={candidatesLoading}
              busy={jobBusy}
              busyOverlay={{
                message: plan.applyResolutionPlan.isPending ? 'Applying resolution plan…' : 'Pipeline running…',
              }}
              actionFeedback={
                saves.failures.length
                  ? { message: saves.failures.join(' '), severity: 'error', onDismiss: saves.clearFailures }
                  : null
              }
              columns={[
                {
                  id: 'token',
                  header: 'Token',
                  cell: (r) => (
                    <Typography variant="body2" sx={{ fontWeight: 600, minWidth: 130, overflowWrap: 'anywhere' }}>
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
                ...(payments ? [
                  {
                    id: 'amount',
                    header: 'Amount',
                    align: 'right' as const,
                    cell: (r: CporStewardRow) => Object.entries(r.amounts ?? {}).map(([currency, n]) => (
                      <Box key={currency} sx={{ whiteSpace: 'nowrap' }}>{formatCporAmounts({ [currency]: n })}</Box>
                    )),
                  },
                  ...(activeTab === 'case' ? [{
                    id: 'about',
                    header: 'Payment for',
                    cell: (r: CporStewardRow) => (
                      <Typography variant="caption" component="div" sx={{ minWidth: 130, overflowWrap: 'anywhere' }}>
                        {[r.payment_customers?.join(', '), r.window].filter(Boolean).join(' · ') || '—'}
                      </Typography>
                    ),
                  }] : []),
                ] : [
                  {
                    id: 'units',
                    header: 'Units',
                    align: 'right' as const,
                    cell: (r: CporStewardRow) => formatNullableNumber(r.total_units),
                  },
                  {
                    id: 'value',
                    header: 'Value',
                    align: 'right' as const,
                    cell: (r: CporStewardRow) => formatNullableNumber(r.total_reported_value),
                  },
                ]),
                {
                  id: 'plan_class',
                  header: 'Plan class',
                  cell: (r) =>
                    r.plan_class ? (
                      <Chip size="small" label={String(r.plan_class).replace(/_/g, ' ')} />
                    ) : (
                      '—'
                    ),
                },
                {
                  id: 'top_suggestion',
                  header: 'Target or suggestion',
                  cell: (r) => {
                    const top = r.suggestions?.[0];
                    const target = planTarget(r.id);
                    if (r.version_groups?.length) {
                      return (
                        <Stack spacing={0.25} sx={{ minWidth: 220, overflowWrap: 'anywhere' }}>
                          {r.version_groups.map((g) => (
                            <Typography key={`${g.id}-${g.level}`} variant="caption" component="div">
                              <strong>{confidenceBandLabel(g.level)} · {g.row_count}</strong>{' '}
                              {g.label ?? 'You choose the version'}
                            </Typography>
                          ))}
                        </Stack>
                      );
                    }
                    if (!top && !target) return '—';
                    const reason = top && !target
                      ? cporSuggestionReason(top)
                      : cporMatchReason(r.match_reason ?? '');
                    const support = r.entity_type !== 'product' ? top?.support
                      : top?.support && !target ? 'Open Map to compare product history' : null;
                    return (
                      <Stack spacing={0.25} sx={{ minWidth: 180, overflowWrap: 'anywhere' }}>
                        <Typography variant="body2" sx={{ fontWeight: 600 }}>
                          {target ? <span aria-hidden>→ </span> : null}
                          <span>{target ?? top?.label}</span>
                        </Typography>
                        <Typography variant="caption" color="text.secondary">
                          {target ? 'Plan target' : 'Suggestion only'} · {reason}
                          {support ? <Box component="span" display="block">{support}</Box> : null}
                        </Typography>
                      </Stack>
                    );
                  },
                },
                {
                  id: 'confidence',
                  header: 'Confidence',
                  align: 'right',
                  cell: (r) => <ConfidenceBandCell row={r} />,
                },
                {
                  id: 'actions',
                  header: 'Actions',
                  cell: (r) => (
                    <Stack direction="row" flexWrap="wrap" sx={{ minWidth: 96 }} onClick={(e) => e.stopPropagation()}>
                      <Button
                        size="small"
                        variant="text"
                        disabled={jobBusy || lockOf(r) != null}
                        onClick={() => openDrawer(r)}
                        data-testid={`cpor-historical-row-map-${r.id}`}
                      >
                        {lockOf(r) ?? 'Map…'}
                      </Button>
                      {createAction && lockOf(r) == null ? (
                        <Button
                          size="small"
                          disabled={jobBusy}
                          onClick={() => openDrawer(r, createAction)}
                          data-testid={`cpor-historical-row-create-${r.id}`}
                        >
                          {activeTab === 'case' ? 'New case…' : 'Create…'}
                        </Button>
                      ) : null}
                      {lockOf(r) == null ? (
                        <Button
                          size="small"
                          disabled={jobBusy}
                          onClick={() => openDrawer(r, 'ignore')}
                          data-testid={`cpor-historical-row-ignore-${r.id}`}
                        >
                          Ignore…
                        </Button>
                      ) : null}
                    </Stack>
                  ),
                },
              ]}
              selection={workspaceSelection}
              onRowClick={(row) => openDrawer(row)}
              getRowSx={(row) => {
                if (lockOf(row) != null) return { opacity: 0.5 };
                const selected = selectedIdSet.has(row.id);
                const drawerOpen = effectiveDetailCandidate?.id === row.id;
                if (selected || drawerOpen) {
                  return { bgcolor: 'action.selected', cursor: 'pointer' };
                }
                return { cursor: 'pointer' };
              }}
              tabsSlot={
                <StewardEntityTabsBar
                  tabs={tabs}
                  activeTab={activeTab}
                  onChange={setActiveTab}
                  counts={counts}
                  busy={jobBusy}
                  testIdPrefix={importer.testIdPrefix}
                  ariaLabel={payments ? 'CPOR payment matching' : 'CPOR historical entity resolution'}
                  formatTabAriaLabel={formatCporEntityTabLabel}
                />
              }
              filtersSlot={
                <Stack spacing={1.5}>
                  <StewardCandidateFilters
                    filters={activeFilters}
                    onChange={setActiveFilters}
                    visibleCount={filteredRows.length}
                    totalCount={openTotal}
                    hideEntityFilter
                    hidePartyFilter
                    hideProvisionalQueue
                    hideMatchToggles
                    showProductMatchStatusChips
                    productMatchStatusCounts={productMatchStatusCounts}
                    clearToDefault={() => defaultCporFiltersForTab(activeTab)}
                    isAtDefault={(filters) => {
                      const def = defaultCporFiltersForTab(activeTab);
                      return filters.queue === def.queue && filters.entity === def.entity;
                    }}
                  />
                  <TextField
                    size="small"
                    fullWidth
                    label={payments ? 'Search this tab' : 'Search this page'}
                    value={searchInput}
                    onChange={(e) => setSearchInput(e.target.value)}
                    placeholder={payments ? 'A name, case code or suggestion' : 'Refine by token, status, or row count'}
                    disabled={jobBusy}
                    data-testid="cpor-historical-steward-search"
                  />
                </Stack>
              }
              toolbarSlot={
                <Stack
                  ref={workspaceToolbarRef}
                  direction="row"
                  spacing={1}
                  alignItems="center"
                  flexWrap="wrap"
                  useFlexGap
                >
                  {([
                    ['cpor-bulk-map-open', CPOR_MAP_ACTION[activeTab], 'Bulk map…'],
                    ['cpor-bulk-provisional-open', createAction, activeTab === 'case' ? 'Bulk new case…' : 'Bulk provisional…'],
                    ['cpor-bulk-ignore-open', 'ignore', 'Bulk ignore…'],
                  ] as const).map(([testId, action, label]) => action ? (
                    <Button
                      key={testId}
                      size="small"
                      variant={bulkAction === action ? 'contained' : 'outlined'}
                      disabled={jobBusy || filteredRows.length === 0}
                      onClick={() => setBulkAction(action)}
                      data-testid={testId}
                    >
                      {label}
                    </Button>
                  ) : null)}
                      {partyTab && (
                        <Button size="small" variant="outlined"
                          disabled={jobBusy || !reviewRows.length || summaryQuery.isError || candidatesPage.query.isError}
                          onClick={() => setPreview({ mode: 'review', jobId: importJobId, rows: reviewRows, checked: [] })}>
                          Review suggestions ({reviewRows.length}{mediumRows.length ? `, ${mediumRows.length} Medium` : ''})
                        </Button>
                      )}
                      <Button
                        size="small"
                        variant="outlined"
                        disabled={
                          planBlocked || !filteredRows.some((c) => readyNames.has(c.id))
                        }
                        onClick={() => setSelectedIds(visibleRowIds.filter((id) => readyNames.has(id)))}
                        data-testid="cpor-plan-select-visible-ready"
                      >
                        Select visible ready
                      </Button>
                      <Button
                        size="small"
                        variant="outlined"
                        disabled={!selectedReady.length || planBlocked}
                        onClick={() => setPreview({
                          mode: 'selected', rows: selectedReady, revision: summaryQuery.data?.revision,
                        })}
                        data-testid="cpor-resolution-plan-apply-selected"
                      >
                        Apply selected ready ({selectedReady.length})
                      </Button>
                      <Typography variant="caption" color="text.secondary">
                        {selectedIds.length} selected · {selectedReady.length} ready in selection
                      </Typography>
                      {selectedIds.length ? (
                        <Button size="small" onClick={() => setSelectedIds([])}>Clear selection</Button>
                      ) : null}
                      <CporNamesExport
                        entity={activeTab}
                        rows={summaryQuery.data?.candidate_snapshot?.[activeTab] ?? candidatesPage.candidates}
                      />
                      <Box sx={{ flexGrow: 1 }} />
                  <StewardCandidatesPagination
                    page={candidatesPage.page}
                    pageCount={candidatesPage.pageCount}
                    pageSize={candidatesPage.pageSize}
                    total={openTotal}
                    skip={candidatesPage.skip}
                    pageItemCount={filteredRows.length}
                    busy={jobBusy}
                    onPageChange={candidatesPage.setPage}
                    onPageSizeChange={candidatesPage.setPageSize}
                  />
                </Stack>
              }
              bulkFormSlot={
                bulkAction ? (
                  <Box sx={{ maxWidth: 560 }}>
                    <CporBulkActions
                      key={activeTab}
                      importJobId={importJobId}
                      entity={activeTab}
                      rows={selectedFree}
                      actions={actions}
                      initialAction={bulkAction}
                      mayCreate={mayCreate}
                      caseChannels={caseChannels}
                      onRun={runBulk}
                      onClose={() => {
                        setBulkAction(null);
                        workspaceToolbarRef.current?.querySelector<HTMLElement>('button')?.focus();
                      }}
                    />
                  </Box>
                ) : null
              }
            />
          </Box>
        }
        drawer={drawer}
      />
    </Stack>
  );
}
