import type { QueryClient } from '@tanstack/react-query';

import type { ImportStewardListCopy } from '@/features/import-steward/importStewardCandidateWorkspace.types';

/** ``case``: the case a payment belongs to. Only payment files have that tab. */
export type CporEntityTabId = 'product' | 'customer' | 'distributor' | 'case';

export type CporEntityTabDef = { id: CporEntityTabId; label: string; testId: string };

export const CPOR_PAYMENT_TAB_DEFS: ReadonlyArray<CporEntityTabDef> = [
  { id: 'customer', label: 'Customers', testId: 'cpor-payment-tab-customer' },
  { id: 'distributor', label: 'Distributors', testId: 'cpor-payment-tab-distributor' },
  { id: 'case', label: 'Cases', testId: 'cpor-payment-tab-case' },
];

export const CPOR_ENTITY_TAB_DEFS: ReadonlyArray<CporEntityTabDef> = [
  { id: 'product', label: 'Products', testId: 'cpor-historical-tab-product' },
  { id: 'customer', label: 'Customers', testId: 'cpor-historical-tab-customer' },
  { id: 'distributor', label: 'Distributors', testId: 'cpor-historical-tab-distributor' },
] as const;

export function formatCporEntityTabLabel(
  tab: Pick<CporEntityTabDef, 'label'>,
  total: number | null,
  needsWork: number | null
): string {
  const count = total == null ? '…' : String(total);
  const needs = needsWork != null && needsWork > 0 ? `, ${needsWork} needs work` : '';
  return `${tab.label} (${count}${needs})`;
}

const listShellCopy = {
  title: 'CPOR historical unresolved tokens',
  description:
    'Each name covers all its open rows, except a name that several products share: that is matched per customer and period. Similar names need confirmation. Use Review suggestions on Customers or Distributors to confirm several matches together.',
  emptyOpenListMessage: 'All tokens resolved for this entity.',
  emptyFilteredMessage: 'No tokens match this search. Clear the filter or pick another entity tab.',
  loadingLabel: 'Loading…',
  loadingMessage: 'Loading unresolved tokens for this import job…',
} satisfies ImportStewardListCopy;

/** Query keys of one importer. Each keeps its own data, also for the same job number. */
const stewardConfig = <T extends 'historical' | 'payment'>(name: T, listDomainId: string, copy: ImportStewardListCopy) => ({
  listDomainId,
  listShellCopy: copy,
  summaryQueryKey: (importJobId: number) => ['cpor', name, 'summary', importJobId] as const,
  candidatesRootQueryKey: (importJobId: number) =>
    ['cpor', name, 'candidates', importJobId] as const,
  /** Server-paginated candidates page (Unit C, S12) — plan_class filters server-side (S9 collision fix). */
  candidatesPageQueryKey: (
    importJobId: number,
    entity: CporEntityTabId,
    skip: number,
    limit: number,
    planClass?: CporPlanClass | null,
    /** When the summary these pages belong to was read. */
    listReadAt?: number
  ) =>
    [
      'cpor',
      name,
      'candidates',
      importJobId,
      'page',
      entity,
      skip,
      limit,
      planClass ?? 'all',
      listReadAt ?? 0,
    ] as const,
  resolutionSuggestionsQueryKeyPrefix: (importJobId: number) =>
    ['cpor', name, 'resolution-suggestions', importJobId] as const,
  resolutionSuggestionsQueryKey: (importJobId: number, candidateIdsKey: string) =>
    ['cpor', name, 'resolution-suggestions', importJobId, candidateIdsKey] as const,
  progressQueryKey: (importJobId: number) =>
    ['import-job-pipeline-progress', `cpor_${name}_import`, importJobId] as const,
});

export const CPOR_HISTORICAL_STEWARD_CONFIG = stewardConfig('historical', 'cpor_historical_cases', listShellCopy);

export const CPOR_PAYMENT_STEWARD_CONFIG = stewardConfig('payment', 'cpor_payment_evidence', {
  ...listShellCopy,
  title: 'Payment names and cases to match',
  description:
    'Each name or case code covers all its open payments. Similar names need confirmation. Use Review suggestions on ' +
    'Customers or Distributors to confirm several matches together. A payment without a case still loads, and can be ' +
    'linked later.',
  emptyOpenListMessage: 'Everything on this tab is matched.',
  loadingMessage: 'Loading the open names of this payment file…',
});

export type CporStewardConfig = typeof CPOR_HISTORICAL_STEWARD_CONFIG | typeof CPOR_PAYMENT_STEWARD_CONFIG;

export type CporPlanClass =
  | 'ready_to_map'
  | 'ambiguous_eligible'
  | 'no_match'
  | 'needs_review';

const BLOCK_REASONS: Record<string, string> = {
  native_collision: 'this case ID belongs to a case created in CIP, which is never overwritten',
  case_code_collision_native: 'this case ID belongs to a case created in CIP, which is never overwritten',
  unresolved_product: 'product not resolved',
  unresolved_customer: 'customer not resolved',
  unresolved_distributor: 'distributor not resolved',
  edited_in_cip: 'a person changed this case in CIP after the last import',
  previous_product_mapping: 'an earlier product choice needs confirmation',
  status_unknown: 'no row gives a status that can be used',
};

export function describeBlockReason(reason: string): string {
  if (BLOCK_REASONS[reason]) return BLOCK_REASONS[reason];
  if (reason.includes('native_collision')) return BLOCK_REASONS.native_collision;
  const applyError = /^apply[ _]error:(?:[A-Za-z]+Error:)?(.*)$/.exec(reason);
  if (applyError) {
    const detail = applyError[1].trim();
    if (detail === 'channel not configured' || detail === 'channel_not_configured') {
      return 'not written: no CPOR channels are set up (Settings)';
    }
    if (detail.startsWith('unknown channel=') || detail.startsWith('unknown_channel=')) {
      return `not written: channel "${detail.split('=')[1]}" is not one of the CPOR channels set up in Settings`;
    }
    return `not written: ${detail.replace(/_/g, ' ')}`;
  }
  return reason.replace(/_/g, ' ');
}

export type PreviousProduct = {
  id: number;
  token: string;
  product_id: number;
  label: string;
  row_count: number;
  case_codes: string[];
};

export type CporVersionLevel = 'high' | 'medium' | 'low';

/** Rows of one shared name that get the same version at the same level (BACKLOG-307). */
export type CporVersionGroup = {
  id: number;
  candidate_id: number;
  token: string;
  /** Null for low: a person picks. */
  product_id: number | null;
  label: string | null;
  level: CporVersionLevel;
  row_count: number;
  line_ids: number[];
  case_codes: string[];
  customer_count: number;
  from: string | null;
  to: string | null;
  /** The reason most rows have; ``reason_count`` says how many different ones there are. */
  reason: string;
  reason_count: number;
};

/** What the list shows of a group. */
export type CporVersionGroupBrief = Pick<CporVersionGroup, 'id' | 'level' | 'product_id' | 'label' | 'row_count'>;

/** One customer, distributor and period of a shared name. */
export type CporVersionRow = {
  key: number;
  customer: string | null;
  customer_matched: boolean;
  distributor: string | null;
  distributor_matched: boolean;
  start: string | null;
  end: string | null;
  level: CporVersionLevel;
  product_id: number | null;
  reason: string;
  row_count: number;
  line_ids: number[];
  case_codes: string[];
};

/** One of the products that share a name, with what the open rows say about it. */
export type CporVersionProduct = {
  product_id: number;
  part_number: string | null;
  ean: string | null;
  name: string;
  /** Catalogue fields that are not the same for all of them. */
  differs: Array<{ field: string; value: string }>;
  /** Open rows it is suggested for. */
  rows: number;
  customers: number;
  high: number;
  medium: number;
  saved_rows: number;
};

/** The rows of one shared name without a suggestion. ``product_id``: suggested most often for the others. */
export type CporRemainingVersions = CporVersionGroup & {
  products: Array<{ product_id: number; label: string; rows: number; saved_rows: number }>;
};

export type CporMatchedName = {
  /** One name matched to one record in one action. */
  key: string;
  id: number;
  entity: CporEntityTabId;
  token: string;
  target_id: number;
  target: string;
  row_count: number;
  how: 'whole_name' | 'apply_ready' | 'created' | 'rows';
  level: CporVersionLevel | null;
  by: string | null;
  at: string | null;
};

/** What an undo would do (preview) or did, per match. */
export type CporUndoAnswer = {
  results: Array<{
    key: string;
    ok: boolean;
    entity: CporEntityTabId | null;
    token: string | null;
    target: string | null;
    /** Rows that go back to open. */
    row_count: number;
    stay_loaded: number;
    stay_other: number;
    remembered: boolean;
    forgotten?: boolean;
    detail: string | null;
  }>;
  totals: {
    ok_count: number; not_ok_count: number; rows: number; stay_loaded: number; stay_other: number; remembered: number;
  };
};

export type CporIgnoredName = {
  id: number;
  entity: CporEntityTabId;
  token: string;
  row_count: number;
  case_count: number;
  total_units: number;
  total_support: number;
  by: string | null;
  at: string | null;
  notes: string | null;
  /** Of payments, per currency. */
  amounts?: CporAmounts;
};

/** Amounts per currency. Currencies are never added together. */
export type CporAmounts = Record<string, number>;

/** Cases that ignored names leave out whole, and the rows missing from cases that load. */
export type CporIgnoredCases = { cases_left_out: string[]; cases_partly: Record<string, number> };

/** Cases with one reason to look at them. ``decide``: what a person has to decide, or null. */
export type CporCaseCheckGroup = {
  reason: string;
  title: string;
  decide: string | null;
  case_count: number;
  cases: Array<{ case_code: string; case_id: number | null; notes: string[] }>;
};

export type CporFileGroup = 'loaded' | 'load' | 'held' | 'ignored' | 'file_leaves_out' | 'no_case_id' | 'file';
export type CporFileAccountData = Partial<Record<CporFileGroup, { rows: number; cases: number } & Partial<Record<
  'estimate_qty' | 'result_qty' | 'ttl_support' | 'ttl_support_usd' | 'ttl_result' | 'ttl_result_usd', number
>>>>;

export type CporHistoricalSummary = {
  ignored?: CporIgnoredCases & { names: CporIgnoredName[] };
  /** Every row of the file, by what happens to it when the ready cases are applied. */
  file_account?: CporFileAccountData;
  /** The plan, from the same candidates as the totals. */
  plan?: Record<string, unknown>;
  /** The staged rows this was made from. Sent back when applying, so an old list is refused. */
  revision?: string;
  version_levels?: Record<CporVersionLevel, { rows: number; cases: number; groups: number }>;
  /** Suggestions that wait for one bulk confirm. Sent for jobs of any size. */
  medium_versions?: CporVersionGroup[];
  /** Rows of shared names without a suggestion, one line per name. */
  remaining_versions?: CporRemainingVersions[];
  /** Automatic choices that can still be undone, newest first. */
  automatic_versions?: Array<{ batch: string; at: string; actor: string | null; rows: number }>;
  case_blockers?: Record<string, string[]>;
  /** Plain reasons for a held case, by case code. */
  held_notes?: Record<string, string[]>;
  /** What a person should look at, by reason: in cases that are loaded, and in cases that would load. */
  loaded_checks?: CporCaseCheckGroup[];
  ready_checks?: CporCaseCheckGroup[];
  previous_products?: PreviousProduct[];
  /** Payments: the channels a new case can have. */
  case_channels?: string[];
  id: number;
  stage: string;
  status: string;
  file_name: string | null;
  staging_count: number;
  candidate_snapshot?: Partial<Record<CporEntityTabId, CporHistoricalCandidate[]>> | null;
  unresolved_counts: Partial<Record<CporEntityTabId, number>>;
  plan_class_counts?: Partial<
    Record<CporEntityTabId, Partial<Record<CporPlanClass, number>>>
  >;
  /** Every case is in one: in CIP already, in CIP and apply settles it, would load now, cannot load. */
  cases_loaded?: number;
  cases_to_update?: number;
  cases_ready: number;
  cases_blocked: number;
  cpor_historical?: Record<string, unknown>;
};

/** What Apply would do now, in words for the button and the dialog. */
export function describeApply(summary: CporHistoricalSummary) {
  const ready = summary.cases_ready;
  const update = summary.cases_to_update ?? 0;
  return {
    count: ready + update,
    button: !ready && !update
      ? 'Nothing to apply'
      : !ready
        ? `Update ${update} case(s)`
        : `Apply ${ready} ready case(s)${update ? ` and update ${update}` : ''}`,
    text: [
      ready ? `${ready} ready case(s) are written as historical cases.` : '',
      update ? `${update} loaded case(s) become settled, because their ended rows have no result. Their figures do not change.` : '',
    ].filter(Boolean).join(' '),
  };
}

export type CporCandidateSuggestion = {
  dim_id: number;
  label: string;
  score: number;
  reason: string;
  support?: string;
};

export type CporHistoricalCandidate = {
  /** Persisted token-surrogate row key (Unit C, D-014) — stable across pagination/re-fetch. */
  id: number;
  entity: string;
  token: string;
  row_count: number;
  status: string;
  confidence?: number | null;
  confidence_band?: 'high' | 'medium' | 'low';
  plan_class?: CporPlanClass | string | null;
  match_reason?: string | null;
  suggestions?: CporCandidateSuggestion[];
  version_groups?: CporVersionGroupBrief[];
  /** S6/S4 staging-line enrichment aggregates (Unit C Phase 2) — never null-stubbed on the client. */
  sample_raw_values?: string[];
  case_codes?: string[];
  total_units?: number | null;
  total_reported_value?: number | null;
  /** Of payments, per currency. */
  amounts?: CporAmounts;
  /** Of a case code in a payment file: who paid, for when and for what. */
  payment_customers?: string[];
  window_start?: string | null;
  window_end?: string | null;
  promotion_type_raw?: string | null;
};

export type CporCandidatesPageResponse = {
  entity: CporEntityTabId;
  candidates: CporHistoricalCandidate[];
  items: CporHistoricalCandidate[];
  total: number;
  skip: number;
  limit: number;
  counts: Record<string, number>;
  plan_class_counts?: CporHistoricalSummary['plan_class_counts'];
};

/** The summary holds the plan, and the pages of a long list follow it: one read refreshes all. */
export function invalidateCporHistoricalStewardQueries(qc: QueryClient, importJobId: number) {
  void qc.invalidateQueries({ queryKey: CPOR_HISTORICAL_STEWARD_CONFIG.summaryQueryKey(importJobId) });
}
