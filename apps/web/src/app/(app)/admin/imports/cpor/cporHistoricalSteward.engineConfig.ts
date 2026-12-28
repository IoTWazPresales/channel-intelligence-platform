/**
 * CPOR historical steward engine: plan core (Unit C Phase 5) and the shared bulk actions (BACKLOG-307).
 *
 * Mirrors shipment consumer #2 (`shipmentSteward.engineConfig.ts`): no DSI geo compose. Every bulk
 * action answers at once, so there is no background task to poll. Own resolution-plan slot:
 * poll via `.../resolution-plan-task/{task_id}` (never the SLOT_MAIN `.../progress` endpoint).
 */
import type { QueryClient } from '@tanstack/react-query';

import {
  chunkDsiBulkCandidateIds,
  mergeDsiBulkApplyResponses,
  mergeDsiBulkPreviewResponses,
} from '@/features/import-steward/stewardBulkStewardChunking';
import type {
  StewardBulkEngineConfig,
  StewardPlanEngineConfig,
} from '@/features/import-steward/stewardEngine.types';

import { pollCporResolutionPlanTask } from './cporResolutionPlanTaskPoll';
import {
  CPOR_HISTORICAL_STEWARD_CONFIG,
  invalidateCporHistoricalStewardQueries,
} from './cporHistoricalSteward.config';

async function cporWaitForBulkIdle(_importJobId: number): Promise<void> {
  /* CPOR bulk actions hold no background slot — nothing to wait on. */
}

function cporNotifyAsyncPipelineStarted(
  qc: QueryClient,
  importJobId: number,
  _args: { taskId?: string | null }
) {
  void qc.invalidateQueries({ queryKey: ['background-tasks-active'] });
  void qc.invalidateQueries({ queryKey: CPOR_HISTORICAL_STEWARD_CONFIG.summaryQueryKey(importJobId) });
}

function cporNoopCache(_qc: QueryClient, _importJobId: number, _ids: number[]) {
  /* CPOR invalidates queries wholesale after apply (each row targets a different dim). */
}

/** Plan engine binding for the CPOR historical steward resolution section. */
export const CPOR_HISTORICAL_ENGINE_CONFIG: StewardPlanEngineConfig = {
  resolutionSuggestionsQueryKey: (importJobId, candidateIdsKey) =>
    CPOR_HISTORICAL_STEWARD_CONFIG.resolutionSuggestionsQueryKey(importJobId, candidateIdsKey),
  resolutionSuggestionsQueryKeyPrefix: (importJobId) =>
    CPOR_HISTORICAL_STEWARD_CONFIG.resolutionSuggestionsQueryKeyPrefix(importJobId),
  candidatesQueryKey: (importJobId) => CPOR_HISTORICAL_STEWARD_CONFIG.candidatesRootQueryKey(importJobId),

  computePlanAsyncPath: (importJobId) =>
    `/api/v1/cpor/historical-import/jobs/${importJobId}/resolution-plan/compute-async`,
  applyPlanAsyncPath: (importJobId) =>
    `/api/v1/cpor/historical-import/jobs/${importJobId}/resolution-plan/apply-async`,
  revalidatePath: (importJobId) => `/api/v1/cpor/historical-import/jobs/${importJobId}/validate`,

  // Single kind for both compute + apply (shipment `shipment_bulk` pattern), matching the
  // backend's own KIND_CPOR_RESOLUTION_PLAN constant (import_background_slots.py).
  computeBackgroundKind: 'cpor_resolution_plan',
  applyBackgroundKind: 'cpor_resolution_plan',
  computeBackgroundLabel: (importJobId) => `Computing CPOR resolution plan (job ${importJobId})`,
  applyBackgroundLabel: (importJobId) => `Applying CPOR resolution plan (job ${importJobId})`,

  pollComputeTask: async (importJobId, taskId) =>
    pollCporResolutionPlanTask<Record<string, unknown>>(importJobId, taskId),
  pollApplyTask: async (importJobId, taskId) =>
    pollCporResolutionPlanTask<Record<string, unknown>>(importJobId, taskId),
  fetchApplyResultIfTerminal: async () => null,

  waitForBulkIdle: cporWaitForBulkIdle,
  notifyAsyncPipelineStarted: cporNotifyAsyncPipelineStarted,

  invalidateStewardQueries: (qc, importJobId) => invalidateCporHistoricalStewardQueries(qc, importJobId),
  invalidateTabCounts: (qc, importJobId) => invalidateCporHistoricalStewardQueries(qc, importJobId),
  removeCandidatesFromCache: cporNoopCache,
  evictCandidatesFromPlanCache: cporNoopCache,

  planToolbarTestIds: {
    toolbar: 'cpor-resolution-plan-toolbar',
    refresh: 'cpor-resolution-plan-refresh',
    optionsOpen: 'cpor-plan-options-open',
    optionsMenu: 'cpor-plan-options-menu',
    globalSuspicious: 'cpor-plan-global-suspicious',
    refreshEffective: 'cpor-resolution-plan-refresh-effective',
    panelLoading: 'cpor-resolution-plan-loading',
    refreshing: 'cpor-resolution-plan-refreshing',
    suspiciousHint: 'cpor-plan-suspicious-hint',
    suggestionsError: 'cpor-resolution-suggestions-error',
    effectiveError: 'cpor-resolution-plan-effective-error',
  },
  drawerTestIds: {
    root: 'cpor-historical-candidate-steward-drawer',
    close: 'cpor-historical-steward-drawer-close',
    ariaLabel: 'CPOR historical candidate steward',
  },

  titleForCandidate: (candidate) => {
    const et = (candidate.entity_type || '').trim();
    if (et === 'distributor') return 'Distributor steward';
    if (et === 'customer') return 'Customer steward';
    return 'Product steward';
  },

  planToolbarCopy: {
    refreshLabel: 'Refresh plan',
    refreshPendingLabel: 'Computing plan…',
    computingMessage: 'Computing the resolution plan across all tabs and pages…',
    refreshingMessage: 'Updating mappings across all tabs and pages…',
  },
};

const bulkPath = (importJobId: number, step: 'preview' | 'apply') =>
  `/api/v1/cpor/historical-import/jobs/${importJobId}/steward-bulk-${step}`;

/** Align with ``MAX_CREATE`` and ``MAX_NAMES`` in ``bulk_steward.py``. An ignore is never split: its preview
 *  says which cases would not load at all, and that is only right for all names together. */
const CPOR_BULK_MAX_CREATE = 200;
const CPOR_BULK_MAX_NAMES = 5000;

/** Bulk binding for the CPOR historical steward. */
export const CPOR_BULK_CONFIG: StewardBulkEngineConfig = {
  candidatesQueryKey: CPOR_HISTORICAL_ENGINE_CONFIG.candidatesQueryKey,
  invalidateStewardQueries: CPOR_HISTORICAL_ENGINE_CONFIG.invalidateStewardQueries,
  bulkPreviewPath: (importJobId) => bulkPath(importJobId, 'preview'),
  bulkApplyPath: (importJobId) => bulkPath(importJobId, 'apply'),
  bulkAppliesAtOnce: true,
  bulkIgnoreAsyncPath: (importJobId) => bulkPath(importJobId, 'apply'),
  bulkIgnoreBackgroundKind: 'cpor_resolution_plan',
  bulkIgnoreBackgroundLabel: (importJobId) => `CPOR matching (job ${importJobId})`,
  pollBulkProvisionalTask: async () => {
    throw new Error('CPOR matching actions do not run in the background.');
  },
  bulkChunkSize: (action) => (action.startsWith('create_') ? CPOR_BULK_MAX_CREATE : CPOR_BULK_MAX_NAMES),
  chunkBulkCandidateIds: (ids, size) => chunkDsiBulkCandidateIds(ids, size),
  mergeBulkPreviewResponses: (importJobId, action, parts) =>
    parts.length === 1 ? parts[0]! : mergeDsiBulkPreviewResponses(importJobId, action as never, parts as never),
  mergeBulkApplyResponses: (importJobId, action, parts) =>
    parts.length === 1 ? parts[0]! : mergeDsiBulkApplyResponses(importJobId, action as never, parts as never),
  bulkActionToStewardAction: () => null,
  optimisticallyApplyBulk: () => undefined,
  formatBulkProposedLabel: (row) => String(row.proposed_display_name ?? ''),
  formatBulkAliasEvidence: (row) => String(row.token ?? ''),
  bulkTestIds: {
    actionForm: 'cpor-bulk-form',
    formCancel: 'cpor-bulk-cancel',
    actionSelectLabelId: 'cpor-bulk-action-label',
    planChannelLabelId: 'cpor-bulk-plan-channel-label',
    provCustomerHint: 'cpor-bulk-customer-hint',
    regionLabelId: 'cpor-bulk-region-label',
    channelLabelId: 'cpor-bulk-channel-label',
    tierLabelId: 'cpor-bulk-tier-label',
    provDistHint: 'cpor-bulk-distributor-hint',
    distSuspicious: 'cpor-bulk-placeholder-ok',
    previewInline: 'cpor-bulk-preview',
    apply: 'cpor-bulk-apply',
    previewError: 'cpor-bulk-preview-error',
    applyError: 'cpor-bulk-apply-error',
    applySummary: 'cpor-bulk-summary',
    previewTable: 'cpor-bulk-preview-list',
    applyAllConfirm: 'cpor-bulk-apply-all-confirm',
    customerSearch: 'cpor-bulk-customer-search',
    customerSelect: 'cpor-bulk-customer-select',
  },
};
