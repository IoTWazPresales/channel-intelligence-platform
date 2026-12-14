'use client';

/**
 * Steward section for CPOR payment evidence in the Import Centre (Warren 11 Dec 2026).
 *
 * Composes the shared steward engine (contract S1–S8, S11–S13): viewport shell, entity tabs with
 * counts, chip filters + 300 ms search, the candidate workspace, shared drawer chrome + evidence +
 * suggestion cards with search-any-master override, selection with a preview → apply bulk step.
 * Payment names resolve exactly. Ranked suggestions require an explicit mapping (W3).
 * There is no payment resolution plan (W5). Rows are keyed by token within the list: payment
 * tokens have no persisted surrogate (that needs a table, out of this unit).
 */

import { cporMatchReason } from './CporCandidateStewardDrawer';
import {
  Alert,
  Box,
  Button,
  Checkbox,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  FormControlLabel,
  Stack,
  TextField,
  Typography,
} from '@mui/material';
import { useQueries, useQuery, useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import type { BulkTableSelectionMode } from '@/components/bulkTable/BulkSelectionToolbar';
import { BulkSelectionToolbar } from '@/components/bulkTable/BulkSelectionToolbar';
import { EntitySearchAutocomplete } from '@/features/commercial-planner/EntitySearchAutocomplete';
import { ImportStewardCandidateWorkspace } from '@/features/import-steward/ImportStewardCandidateWorkspace';
import { StewardCandidateFilters } from '@/features/import-steward/StewardCandidateFilters';
import { StewardDrawerChrome } from '@/features/import-steward/StewardDrawerChrome';
import { StewardEntityTabsBar, type StewardEntityTabCounts } from '@/features/import-steward/StewardEntityTabsBar';
import { StewardEvidenceSummary } from '@/features/import-steward/StewardEvidenceSummary';
import { StewardLoadingCallout } from '@/features/import-steward/StewardLoadingCallout';
import { StewardPendingButton } from '@/features/import-steward/StewardPendingButton';
import { StewardSuggestionCards } from '@/features/import-steward/StewardSuggestionCards';
import { StewardWorkspaceViewportShell } from '@/features/import-steward/StewardWorkspaceViewportShell';
import { computeImportStewardSelectionHeaderState } from '@/features/import-steward/importStewardSelectionUtils';
import type {
  ImportStewardCandidateRowBase,
  ImportStewardListCopy,
} from '@/features/import-steward/importStewardCandidateWorkspace.types';
import {
  defaultStewardCandidateFilterState,
  type StewardCandidateFilterState,
} from '@/features/import-steward/stewardCandidateFilterLogic';
import { fmtCompact } from '@/features/promotions-funding/format';
import { safeDisplayError } from '@/lib/api';

import { cporDimLabel, fetchCporDimOptions, type CporDimPick } from './cporHistoricalImportApi';
import {
  cporPaymentQueryKeys,
  fetchCporPaymentCandidates,
  fetchCporPaymentFocus,
  fetchCporPaymentSummary,
  mapCporPaymentToken,
  markCporPaymentShellCase,
  type CporPaymentCandidate,
  type CporPaymentEntityTabId,
} from './cporPaymentImportApi';

const TAB_DEFS: ReadonlyArray<{ id: CporPaymentEntityTabId; label: string; testId: string }> = [
  { id: 'customer', label: 'Customers', testId: 'cpor-payment-tab-customer' },
  { id: 'distributor', label: 'Distributors', testId: 'cpor-payment-tab-distributor' },
  { id: 'case', label: 'Unlinked cases', testId: 'cpor-payment-tab-case' },
];

const LIST_COPY = {
  title: 'Payment evidence names to resolve',
  description:
    'Map each customer or distributor name to an existing record. A case ID that matches no case stays unlinked unless you choose to create a shell case for it on apply. Nothing is created automatically.',
  emptyOpenListMessage: 'Nothing to resolve on this tab.',
  emptyFilteredMessage: 'No names match this search. Clear the filter or pick another tab.',
  loadingLabel: 'Loading…',
  loadingMessage: 'Loading names to resolve for this import job…',
} satisfies ImportStewardListCopy;

export type CporPaymentStewardRow = ImportStewardCandidateRowBase & {
  token: string;
  candidate: CporPaymentCandidate;
};

type BulkOutcome = { token: string; error: string | null };

function formatTabLabel(tab: { label: string }, total: number | null, needsWork: number | null): string {
  const count = total == null ? '…' : String(total);
  const needs = needsWork != null && needsWork > 0 ? `, ${needsWork} needs work` : '';
  return `${tab.label} (${count}${needs})`;
}

function defaultFilters(): StewardCandidateFilterState {
  return defaultStewardCandidateFilterState();
}

/** Exact-match evidence: every open token is "no match"; none is ready or ambiguous. */
function filterRows(rows: CporPaymentStewardRow[], filters: StewardCandidateFilterState, search: string) {
  let next = rows;
  if (filters.queue === 'ready_to_map' || filters.queue === 'ambiguous_eligible' || filters.queue === 'provisional') {
    next = [];
  }
  if (!search) return next;
  const needle = search.toLowerCase();
  return next.filter(
    (r) =>
      r.token.toLowerCase().includes(needle) ||
      r.candidate.suggestions?.some((s) => s.label.toLowerCase().includes(needle)) ||
      (r.candidate.sample_case_codes ?? []).some((c) => c.toLowerCase().includes(needle)),
  );
}

/**
 * Row ids are numbers fixed per (tab, token) for the life of the section, so a selection or an open
 * drawer keeps pointing at the same names when the list refetches, re-sorts or shrinks.
 */
function stableRowId(ids: Map<string, number>, entity: CporPaymentEntityTabId, token: string): number {
  const key = `${entity}\u0000${token}`;
  let id = ids.get(key);
  if (id == null) {
    id = ids.size + 1;
    ids.set(key, id);
  }
  return id;
}

function toRows(
  entity: CporPaymentEntityTabId,
  items: CporPaymentCandidate[],
  ids: Map<string, number>,
): CporPaymentStewardRow[] {
  return items.map((c) => ({
    id: stableRowId(ids, entity, c.token),
    entity_type: entity,
    normalized_key: c.token,
    token: c.token,
    row_count: c.row_count,
    total_units: null,
    total_reported_value: c.amount_total ?? null,
    sample_raw_values: entity === 'case' ? [c.token] : (c.sample_case_codes ?? []),
    status: entity === 'case' ? (c.create_shell_case ? 'shell on apply' : 'unlinked') : 'unresolved',
    match_reason: null,
    confidence_score: null,
    context: null,
    candidate: c,
  }));
}

export function CporPaymentImportJobResolutionSection({
  importJobId,
  focusCode,
  busy: busyProp = false,
  onChanged,
}: {
  importJobId: number;
  /** Case ID carried from a Promotions & Funding link (`?code=`). */
  focusCode?: string | null;
  busy?: boolean;
  onChanged?: () => void;
}) {
  const qc = useQueryClient();
  const [activeTab, setActiveTab] = useState<CporPaymentEntityTabId>(focusCode ? 'case' : 'customer');
  const [filters, setFilters] = useState<StewardCandidateFilterState>(defaultFilters);
  const [searchInput, setSearchInput] = useState(focusCode ?? '');
  const [search, setSearch] = useState(focusCode ?? '');
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const [bulkMode, setBulkMode] = useState<BulkTableSelectionMode>('normal');
  const [bulkTarget, setBulkTarget] = useState<CporDimPick | null>(null);
  const [bulkPreviewOpen, setBulkPreviewOpen] = useState(false);
  const [bulkPending, setBulkPending] = useState(false);
  const [detailId, setDetailId] = useState<number | null>(null);
  const [feedback, setFeedback] = useState<{ message: string; severity: 'error' | 'warning' } | null>(null);
  const [summaryNote, setSummaryNote] = useState<{ message: string; severity: 'success' | 'warning' } | null>(null);

  useEffect(() => {
    const t = window.setTimeout(() => setSearch(searchInput.trim()), 300);
    return () => window.clearTimeout(t);
  }, [searchInput]);

  const summaryQuery = useQuery({
    queryKey: cporPaymentQueryKeys.summary(importJobId),
    queryFn: ({ signal }) => fetchCporPaymentSummary(importJobId, signal),
  });

  const candidateQueries = useQueries({
    queries: TAB_DEFS.map((t) => ({
      queryKey: cporPaymentQueryKeys.candidates(importJobId, t.id),
      queryFn: ({ signal }: { signal: AbortSignal }) => fetchCporPaymentCandidates(importJobId, t.id, signal),
    })),
  });
  const tabIndex = TAB_DEFS.findIndex((t) => t.id === activeTab);
  const activeQuery = candidateQueries[tabIndex];

  const focusQuery = useQuery({
    queryKey: cporPaymentQueryKeys.focus(focusCode ?? ''),
    enabled: Boolean(focusCode),
    queryFn: ({ signal }) => fetchCporPaymentFocus(focusCode!, signal),
  });

  const counts: StewardEntityTabCounts<CporPaymentEntityTabId> = useMemo(() => {
    const out = {} as StewardEntityTabCounts<CporPaymentEntityTabId>;
    TAB_DEFS.forEach((t, i) => {
      const items = candidateQueries[i]?.data;
      const n = items == null ? null : items.length;
      out[t.id] = { total: n, needsWork: n };
    });
    return out;
  }, [candidateQueries]);

  const rowIdsRef = useRef(new Map<string, number>());
  const openRows = useMemo(
    () => toRows(activeTab, activeQuery?.data ?? [], rowIdsRef.current),
    [activeTab, activeQuery?.data],
  );
  const filteredRows = useMemo(() => filterRows(openRows, filters, search), [openRows, filters, search]);

  useEffect(() => {
    setSelectedIds([]);
    setBulkMode('normal');
    setBulkTarget(null);
    setDetailId(null);
    setFilters(defaultFilters());
  }, [activeTab]);

  const invalidate = useCallback(() => {
    void qc.invalidateQueries({ queryKey: cporPaymentQueryKeys.root(importJobId) });
    onChanged?.();
  }, [importJobId, onChanged, qc]);

  const refreshing = Boolean(activeQuery?.isFetching || summaryQuery.isFetching);
  const busy = busyProp || bulkPending || refreshing;
  const selectedIdSet = useMemo(() => new Set(selectedIds), [selectedIds]);
  const visibleRowIds = useMemo(() => filteredRows.map((r) => r.id), [filteredRows]);
  const selectedRows = useMemo(() => openRows.filter((r) => selectedIdSet.has(r.id)), [openRows, selectedIdSet]);
  const detail = useMemo(() => openRows.find((r) => r.id === detailId) ?? null, [openRows, detailId]);

  const runBulk = useCallback(
    async (rows: CporPaymentStewardRow[], action: (row: CporPaymentStewardRow) => Promise<unknown>) => {
      setBulkPending(true);
      const outcomes: BulkOutcome[] = [];
      for (const row of rows) {
        try {
          await action(row);
          outcomes.push({ token: row.token, error: null });
        } catch (e) {
          outcomes.push({ token: row.token, error: safeDisplayError(e) });
        }
      }
      setBulkPending(false);
      const failed = outcomes.filter((o) => o.error);
      const done = outcomes.length - failed.length;
      setSummaryNote(
        failed.length === 0
          ? { severity: 'success', message: `Done for ${done} of ${outcomes.length}.` }
          : {
              severity: 'warning',
              message: `Done for ${done} of ${outcomes.length}. Not done: ${failed
                .map((f) => `${f.token} (${f.error})`)
                .join('; ')}`,
            },
      );
      setSelectedIds([]);
      setBulkMode('normal');
      setBulkTarget(null);
      invalidate();
      return outcomes;
    },
    [invalidate],
  );

  const bulkAction = useCallback(
    (row: CporPaymentStewardRow) => {
      if (activeTab === 'case') {
        return markCporPaymentShellCase({ jobId: importJobId, caseCode: row.token, enabled: true });
      }
      if (!bulkTarget) return Promise.reject(new Error('Pick a record to map to'));
      return mapCporPaymentToken({ jobId: importJobId, entity: activeTab, token: row.token, dimId: bulkTarget.id });
    },
    [activeTab, bulkTarget, importJobId],
  );

  const fetchOptions = useCallback(
    (q: string, signal: AbortSignal) =>
      activeTab === 'case' ? Promise.resolve([]) : fetchCporDimOptions(activeTab, q, signal),
    [activeTab],
  );

  const loadError = activeQuery?.isError ? safeDisplayError(activeQuery.error) : null;
  const focusRows = focusQuery.data?.focus_rows ?? [];

  const drawer = detail ? (
    <CporPaymentCandidateDrawer
      key={`${activeTab}-${detail.token}`}
      row={detail}
      entity={activeTab}
      jobId={importJobId}
      busy={busy}
      onClose={() => setDetailId(null)}
      onDone={(message) => {
        setSummaryNote({ severity: 'success', message });
        setDetailId(null);
        invalidate();
      }}
    />
  ) : null;

  return (
    <Stack spacing={2} data-testid="cpor-payment-import-job-resolution-section">
      {focusCode ? (
        <Alert severity="info" data-testid="cpor-payment-code-focus">
          Case ID <strong>{focusCode}</strong>:{' '}
          {focusQuery.isLoading
            ? 'loading applied evidence…'
            : focusQuery.isError
              ? 'applied evidence could not be loaded.'
              : focusRows.length === 0
                ? 'no applied payment evidence has this case ID yet.'
                : `${focusRows.length} applied evidence row(s): ${focusRows
                    .map(
                      (r) =>
                        `${r.payment_status ?? 'no status'} ${fmtCompact(r.amount, r.currency_code ?? 'USD')}${
                          r.case_id == null ? ' (unlinked)' : ` (case ${r.case_id})`
                        }`,
                    )
                    .join(', ')}.`}{' '}
          The list below is filtered to it.
        </Alert>
      ) : null}

      {summaryQuery.data ? (
        <Alert severity="info" data-testid="cpor-payment-summary">
          {summaryQuery.data.summary.row_count} rows · {summaryQuery.data.summary.distinct_case_codes} case IDs ·{' '}
          {summaryQuery.data.summary.linked_case_count} rows linked to a case ·{' '}
          {summaryQuery.data.summary.unlinked_case_count} unlinked · {summaryQuery.data.summary.shell_marked_count}{' '}
          marked for a shell case
        </Alert>
      ) : null}

      {summaryNote ? (
        <Alert severity={summaryNote.severity} onClose={() => setSummaryNote(null)} data-testid="cpor-payment-bulk-summary">
          {summaryNote.message}
        </Alert>
      ) : null}

      {refreshing || bulkPending ? (
        <StewardLoadingCallout
          message={bulkPending ? 'Applying the selected mappings…' : 'Updating payment names and case counts…'}
          testId="cpor-payment-loading"
        />
      ) : null}

      {summaryQuery.isError ? <Alert severity="error">{safeDisplayError(summaryQuery.error)}</Alert> : null}

      {loadError ? (
        <Alert severity="error" data-testid="cpor-payment-load-error">
          Could not load the names to resolve: {loadError}
        </Alert>
      ) : null}

      <Dialog open={bulkPreviewOpen} onClose={() => setBulkPreviewOpen(false)} data-testid="cpor-payment-bulk-preview">
        <DialogTitle>
          {activeTab === 'case' ? 'Create shell cases on apply?' : `Map ${selectedRows.length} name(s)?`}
        </DialogTitle>
        <DialogContent>
          <Typography variant="body2" sx={{ mb: 1 }}>
            {activeTab === 'case'
              ? 'Each case ID below gets a draft shell case when you apply, if its customer is resolved. Existing cases are never changed.'
              : `Each name below is mapped to ${bulkTarget ? cporDimLabel(bulkTarget) : '—'}.`}
          </Typography>
          <Stack component="ul" sx={{ pl: 2, m: 0 }}>
            {selectedRows.map((r) => (
              <Typography component="li" variant="body2" key={r.token}>
                {r.token} · {r.row_count} rows
              </Typography>
            ))}
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setBulkPreviewOpen(false)}>Cancel</Button>
          <StewardPendingButton
            variant="contained"
            pending={bulkPending}
            disabled={busy || !selectedRows.length}
            pendingLabel="Applying…"
            data-testid="cpor-payment-bulk-confirm"
            onClick={() => {
              setBulkPreviewOpen(false);
              void runBulk(selectedRows, bulkAction);
            }}
          >
            Apply
          </StewardPendingButton>
        </DialogActions>
      </Dialog>

      <StewardWorkspaceViewportShell
        bordered
        rootTestId="cpor-payment-steward-workspace-viewport-shell"
        left={
          <Box sx={{ flex: 1, minHeight: 0, minWidth: 0, display: 'flex', flexDirection: 'column' }}>
            <ImportStewardCandidateWorkspace
              embedded
              keepTableWhenFilterEmpty
              rootTestId="cpor-payment-steward-candidate-workspace"
              listDomainId="cpor_payment_evidence"
              importJobId={importJobId}
              copy={LIST_COPY}
              openRows={openRows}
              filteredRows={filteredRows}
              isLoading={Boolean(activeQuery?.isLoading)}
              busy={busy}
              busyOverlay={{ message: bulkPending ? 'Applying to the selected names…' : 'Working…' }}
              actionFeedback={feedback ? { ...feedback, onDismiss: () => setFeedback(null) } : null}
              columns={[
                {
                  id: 'token',
                  header: activeTab === 'case' ? 'Case ID' : 'Name in file',
                  cell: (r) => (
                    <Stack spacing={0.25}>
                      <Typography variant="body2" sx={{ fontWeight: 600, wordBreak: 'break-word' }}>
                        {r.token}
                      </Typography>
                      {r.candidate.suggestions?.[0] ? (
                        <Typography variant="caption" color="text.secondary">
                          Suggested: {r.candidate.suggestions[0].label} ({cporMatchReason(r.candidate.suggestions[0].reason)})
                        </Typography>
                      ) : null}
                    </Stack>
                  ),
                },
                { id: 'rows', header: 'Rows', align: 'right', cell: (r) => r.row_count },
                {
                  id: 'amount',
                  header: 'Amount',
                  align: 'right',
                  cell: (r) => (r.total_reported_value == null ? '—' : r.total_reported_value.toLocaleString()),
                },
                {
                  id: 'cases',
                  header: activeTab === 'case' ? 'Customer' : 'Case IDs',
                  cell: (r) =>
                    activeTab === 'case'
                      ? r.candidate.resolved_customer_id != null
                        ? 'Resolved'
                        : 'Not resolved'
                      : (r.candidate.sample_case_codes ?? []).join(', ') || '—',
                },
                { id: 'status', header: 'Status', cell: (r) => r.status },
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
                        setDetailId(r.id);
                      }}
                      data-testid={`cpor-payment-row-open-${r.id}`}
                    >
                      {activeTab === 'case' ? 'Review…' : 'Map…'}
                    </Button>
                  ),
                },
              ]}
              selection={{
                selectedIds: selectedIdSet,
                visibleRowIds,
                headerState: computeImportStewardSelectionHeaderState(visibleRowIds, selectedIdSet),
                onToggle: (id) =>
                  setSelectedIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id])),
                onToggleAllVisible: () => {
                  const all = visibleRowIds.every((id) => selectedIdSet.has(id));
                  setSelectedIds(all ? [] : visibleRowIds);
                },
              }}
              onRowClick={(row) => setDetailId(row.id)}
              getRowSx={(row) =>
                selectedIdSet.has(row.id) || detailId === row.id
                  ? { bgcolor: 'action.selected', cursor: 'pointer' }
                  : { cursor: 'pointer' }
              }
              tabsSlot={
                <StewardEntityTabsBar
                  tabs={TAB_DEFS}
                  activeTab={activeTab}
                  onChange={setActiveTab}
                  counts={counts}
                  busy={busy}
                  testIdPrefix="cpor-payment"
                  ariaLabel="Payment evidence name resolution"
                  formatTabAriaLabel={formatTabLabel}
                />
              }
              filtersSlot={
                <Stack spacing={1.5}>
                  <StewardCandidateFilters
                    filters={filters}
                    onChange={setFilters}
                    visibleCount={filteredRows.length}
                    totalCount={openRows.length}
                    hideEntityFilter
                    hidePartyFilter
                    hideProvisionalQueue
                    hideMatchToggles
                    clearToDefault={defaultFilters}
                    isAtDefault={(f) => f.queue === 'all'}
                  />
                  <TextField
                    size="small"
                    fullWidth
                    label={activeTab === 'case' ? 'Search case IDs' : 'Search names or case IDs'}
                    value={searchInput}
                    onChange={(e) => setSearchInput(e.target.value)}
                    disabled={busy}
                    data-testid="cpor-payment-steward-search"
                  />
                </Stack>
              }
              toolbarSlot={
                <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
                  {bulkMode === 'selecting' ? (
                    <BulkSelectionToolbar
                      mode={bulkMode}
                      selectedCount={selectedIds.length}
                      visibleRowCount={filteredRows.length}
                      onEnterSelectionMode={() => setBulkMode('selecting')}
                      onExitSelectionMode={() => {
                        setBulkMode('normal');
                        setSelectedIds([]);
                        setBulkTarget(null);
                      }}
                      onSelectAllVisible={() => setSelectedIds(visibleRowIds)}
                      onDeselectAll={() => setSelectedIds([])}
                      busy={busy}
                      previewDangerLabel={activeTab === 'case' ? 'Preview shell cases' : 'Preview mapping'}
                      previewDangerDisabled={
                        selectedIds.length === 0 || busy || (activeTab !== 'case' && !bulkTarget)
                      }
                      onPreviewDangerAction={() => setBulkPreviewOpen(true)}
                    />
                  ) : (
                    <Button
                      size="small"
                      variant="outlined"
                      disabled={busy || filteredRows.length === 0}
                      onClick={() => setBulkMode('selecting')}
                      data-testid="cpor-payment-bulk-open"
                    >
                      {activeTab === 'case' ? 'Shell cases for selected…' : 'Map selected to…'}
                    </Button>
                  )}
                  <Typography variant="caption" color="text.secondary">
                    {selectedIds.length} selected
                  </Typography>
                </Stack>
              }
              bulkFormSlot={
                bulkMode === 'selecting' && activeTab !== 'case' ? (
                  <Box sx={{ maxWidth: 420 }} data-testid="cpor-payment-bulk-form">
                    <EntitySearchAutocomplete<CporDimPick>
                      label={`Map selected ${activeTab} names to…`}
                      value={bulkTarget}
                      onChange={setBulkTarget}
                      fetchOptions={fetchOptions}
                      getOptionLabel={cporDimLabel}
                      disabled={busy}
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

function CporPaymentCandidateDrawer({
  row,
  entity,
  jobId,
  busy,
  onClose,
  onDone,
}: {
  row: CporPaymentStewardRow;
  entity: CporPaymentEntityTabId;
  jobId: number;
  busy: boolean;
  onClose: () => void;
  onDone: (message: string) => void;
}) {
  const [target, setTarget] = useState<CporDimPick | null>(null);
  const [shellAlso, setShellAlso] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const c = row.candidate;

  const run = async (fn: () => Promise<unknown>, message: string) => {
    setError(null);
    setPending(true);
    try {
      await fn();
      onDone(message);
    } catch (e) {
      setError(safeDisplayError(e));
    } finally {
      setPending(false);
    }
  };

  const mapName = (dimId: number, label: string) => {
    if (entity === 'case') return;
    void run(
      () => mapCporPaymentToken({ jobId, entity, token: row.token, dimId, createShellCase: shellAlso }),
      `${row.token} mapped to ${label}.`,
    );
  };

  const fetchOptions = useCallback(
    (q: string, signal: AbortSignal) =>
      entity === 'case' ? Promise.resolve([] as CporDimPick[]) : fetchCporDimOptions(entity, q, signal),
    [entity],
  );

  return (
    <StewardDrawerChrome
      title={entity === 'case' ? 'Unlinked case ID' : `Map ${entity}`}
      onClose={onClose}
      rootTestId="cpor-payment-candidate-steward-drawer"
      closeTestId="cpor-payment-steward-drawer-close"
      ariaLabel="Payment evidence name steward"
    >
      <Stack spacing={2}>
        <Box>
          <Typography variant="caption" color="text.secondary">
            {entity === 'case' ? 'Case ID' : 'Name in file'}
          </Typography>
          <Typography variant="body1" sx={{ fontWeight: 600, wordBreak: 'break-word' }}>
            {row.token}
          </Typography>
        </Box>
        <StewardEvidenceSummary
          sampleRawValues={entity === 'case' ? [] : row.sample_raw_values}
          affectedRowCount={row.row_count}
          totalReportedValue={row.total_reported_value}
          testId="cpor-payment-drawer-evidence"
          extras={
            entity === 'case' ? (
              <Typography variant="body2" color="text.secondary">
                {c.window_start ?? '—'} to {c.window_end ?? '—'}
                {c.promotion_type_raw ? ` · ${c.promotion_type_raw}` : ''}
              </Typography>
            ) : null
          }
        />
        {entity === 'case' ? (
          <Stack spacing={1} data-testid="cpor-payment-drawer-shell">
            <Typography variant="body2">
              No case in CIP has this case ID, so its rows are kept as unlinked evidence. You can create a draft shell
              case for it when you apply. An existing case is never changed.
            </Typography>
            {c.resolved_customer_id == null ? (
              <Alert severity="warning">
                Map this case&apos;s customer on the Customers tab first: a shell case needs a resolved customer.
              </Alert>
            ) : null}
            <StewardPendingButton
              variant="outlined"
              pending={pending}
              pendingLabel="Saving…"
              disabled={busy || c.create_shell_case === true}
              data-testid="cpor-payment-drawer-mark-shell"
              onClick={() =>
                void run(
                  () => markCporPaymentShellCase({ jobId, caseCode: row.token, enabled: true }),
                  `${row.token} will get a shell case on apply.`,
                )
              }
            >
              {c.create_shell_case ? 'Shell case on apply' : 'Create shell case on apply'}
            </StewardPendingButton>
          </Stack>
        ) : (
          <StewardSuggestionCards
            suggestions={(c.suggestions ?? []).map((s) => ({
              label: s.label,
              targetId: s.dim_id,
              reason: cporMatchReason(s.reason),
              score: s.score,
              mapDisabled: busy || pending,
              onMap: () => mapName(s.dim_id, s.label),
            }))}
            testId="cpor-payment-suggestion"
            emptyMessage="No ranked suggestions for this name. Search an existing record below. Nothing is created automatically."
            overrideSlot={
              <Stack spacing={1} data-testid="cpor-payment-drawer-override-search">
                <EntitySearchAutocomplete<CporDimPick>
                  label={`Map ${entity} to…`}
                  value={target}
                  onChange={setTarget}
                  fetchOptions={fetchOptions}
                  getOptionLabel={cporDimLabel}
                  disabled={busy || pending}
                />
                {entity === 'customer' ? (
                  <FormControlLabel
                    control={<Checkbox checked={shellAlso} onChange={(_, v) => setShellAlso(v)} />}
                    label="Also create shell cases on apply for this customer's unlinked case IDs"
                  />
                ) : null}
                <StewardPendingButton
                  variant="outlined"
                  pending={pending}
                  pendingLabel="Mapping…"
                  disabled={!target || busy}
                  data-testid="cpor-payment-drawer-map"
                  onClick={() => {
                    if (target) mapName(target.id, cporDimLabel(target));
                  }}
                >
                  Map
                </StewardPendingButton>
              </Stack>
            }
          />
        )}
        {error ? <Alert severity="error">{error}</Alert> : null}
      </Stack>
    </StewardDrawerChrome>
  );
}
