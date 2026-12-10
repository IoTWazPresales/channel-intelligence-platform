import type { QueryClient } from '@tanstack/react-query';

import type { ImportStewardListCopy } from '@/features/import-steward/importStewardCandidateWorkspace.types';

export type CstEntityTabId = 'product' | 'location' | 'customer';

export type CstCandidateSuggestion = {
  dim_id: number;
  label: string;
  score: number;
  reason: string;
  /** Catalogue prefix / learned trailer (Warren 2026-12-04): the identifier matched and what was left. */
  matched_identifier?: string | null;
  matched_field?: string | null;
  leftover?: string | null;
  learned_trailer?: string | null;
  /** D-068: the row's identifiers agree on this product but its catalogue barcode differs from the file's. */
  file_barcodes?: string[] | null;
  catalogue_barcodes?: string[] | null;
};

/** GET /imports/jobs/{job}/cst-candidates/{id}/evidence: the map drawer's evidence (read only). */
export type CstCandidateEvidenceProduct = {
  product_id: number;
  sku?: string | null;
  part_number?: string | null;
  sales_model_name?: string | null;
  ean?: string | null;
  upc?: string | null;
  lifecycle_status?: string | null;
  is_active?: boolean;
  launch_date?: string | null;
  retired_date?: string | null;
  suggested?: boolean;
  suggestion_reason?: string | null;
  shipments: { by_month: Record<string, number>; first: string | null; last: string | null; total_units: number };
  current_in_period: boolean | null;
  current_reason: string;
};

export type CstCandidateEvidence = {
  candidate_id: number;
  token: string;
  customer_id: number | null;
  customer_name: string | null;
  period_from: string | null;
  period_to: string | null;
  match: {
    reason?: string | null;
    matched_identifier?: string | null;
    matched_field?: string | null;
    leftover?: string | null;
    learned_trailer?: string | null;
    score?: number | null;
  } | null;
  products: CstCandidateEvidenceProduct[];
};

export type CstMappingCandidate = {
  id: number;
  import_job_id: number;
  entity_type: string;
  normalized_key: string;
  row_count: number;
  customer_id?: number | null;
  customer_name?: string | null;
  total_units?: number | null;
  total_reported_value?: number | null;
  sample_raw_values?: string[] | null;
  suggested_entity_id?: number | null;
  match_reason?: string | null;
  confidence_score?: number | null;
  status: string;
  plan_class?: string | null;
  ready?: boolean | null;
  context?: Record<string, unknown> | null;
  suggestions?: CstCandidateSuggestion[];
};

export type CstCandidatesPageResponse = {
  items: CstMappingCandidate[];
  total: number;
  skip: number;
  limit: number;
};

export type CstMappingState = {
  variable_customer_feed?: boolean;
  job_id: number;
  status?: string | null;
  stage?: string | null;
  import_mode?: string | null;
  customer_id?: number | null;
  blocking_errors?: string[];
  staged_metadata?: Record<string, unknown>;
  targets?: import('@/features/import-mapping/CanonicalColumnMappingPanel').CanonicalTargetOption[];
};

export const CST_ENTITY_TAB_DEFS: ReadonlyArray<{
  id: CstEntityTabId;
  label: string;
  testId: string;
}> = [
  { id: 'customer', label: 'Customers', testId: 'cst-import-tab-customer' },
  { id: 'product', label: 'Products', testId: 'cst-import-tab-product' },
  { id: 'location', label: 'Locations', testId: 'cst-import-tab-location' },
] as const;

export function formatCstEntityTabLabel(
  tab: Pick<(typeof CST_ENTITY_TAB_DEFS)[number], 'label'>,
  total: number | null,
  needsWork: number | null
): string {
  const count = total == null ? '…' : String(total);
  const needs = needsWork != null && needsWork > 0 ? `, ${needsWork} needs work` : '';
  return `${tab.label} (${count}${needs})`;
}

const listShellCopy = {
  title: 'Sell-through unresolved tokens',
  description:
    'Review source names and match them to existing records.',
  emptyOpenListMessage: 'No open sell-through mapping candidates for this entity.',
  emptyFilteredMessage: 'No tokens match this search. Clear the filter or pick another entity tab.',
  loadingLabel: 'Loading…',
  loadingMessage: 'Loading sell-through mapping candidates…',
} satisfies ImportStewardListCopy;

export const CST_IMPORT_STEWARD_CONFIG = {
  listDomainId: 'customer_sell_through',
  listShellCopy,
  mappingStateQueryKey: (importJobId: number) => ['imports', 'cst-mapping-state', importJobId] as const,
  candidatesPageQueryKey: (
    importJobId: number,
    entity: CstEntityTabId | 'all',
    status: string,
    skip: number,
    limit: number
  ) => ['imports', 'cst-candidates', importJobId, entity, status, skip, limit] as const,
  resolutionSuggestionsQueryKeyPrefix: (importJobId: number) =>
    ['imports', 'cst', 'resolution-suggestions', importJobId] as const,
  resolutionSuggestionsQueryKey: (importJobId: number, candidateIdsKey: string) =>
    ['imports', 'cst', 'resolution-suggestions', importJobId, candidateIdsKey] as const,
};

export function invalidateCstImportStewardQueries(qc: QueryClient, importJobId: number) {
  void qc.invalidateQueries({ queryKey: CST_IMPORT_STEWARD_CONFIG.mappingStateQueryKey(importJobId) });
  void qc.invalidateQueries({ queryKey: ['imports', 'cst-candidates', importJobId] });
  void qc.invalidateQueries({ queryKey: ['imports', 'cst-candidate-counts', importJobId] });
}
