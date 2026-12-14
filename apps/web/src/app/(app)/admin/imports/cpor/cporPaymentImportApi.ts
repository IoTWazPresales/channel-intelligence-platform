import { apiGet, apiPost } from '@/lib/api';

/** Existing payment-evidence endpoints (`/api/v1/cpor/payment-evidence/...`). */

export type CporPaymentEntityTabId = 'customer' | 'distributor' | 'case';

export type CporPaymentSummary = {
  job_id: number;
  status: string;
  stage: string;
  summary: {
    row_count: number;
    linked_case_count: number;
    unlinked_case_count: number;
    shell_marked_count: number;
    customer_unresolved_count: number;
    distributor_unresolved_count: number;
    distinct_case_codes: number;
    amount_sum: number;
  };
  meta?: Record<string, unknown>;
};

export type CporPaymentCandidate = {
  suggestions?: import('./cporHistoricalSteward.config').CporCandidateSuggestion[];
  token: string;
  row_count: number;
  amount_total?: number | null;
  sample_case_codes?: string[];
  create_shell_case?: boolean;
  resolved_customer_id?: number | null;
  window_start?: string | null;
  window_end?: string | null;
  promotion_type_raw?: string | null;
};

export type CporPaymentFocusRow = {
  id: number;
  external_case_code: string;
  case_id: number | null;
  payment_status: string | null;
  amount: number | null;
  currency_code: string | null;
  customer_token: string | null;
};

export const cporPaymentQueryKeys = {
  root: (jobId: number) => ['cpor', 'payment', 'job', jobId] as const,
  summary: (jobId: number) => ['cpor', 'payment', 'job', jobId, 'summary'] as const,
  candidates: (jobId: number, entity: CporPaymentEntityTabId) =>
    ['cpor', 'payment', 'job', jobId, 'candidates', entity] as const,
  focus: (code: string) => ['cpor', 'payment', 'overlay', 'focus', code] as const,
};

export function fetchCporPaymentSummary(jobId: number, signal?: AbortSignal) {
  return apiGet<CporPaymentSummary>(`/api/v1/cpor/payment-evidence/jobs/${jobId}/summary`, { signal });
}

export async function fetchCporPaymentCandidates(
  jobId: number,
  entity: CporPaymentEntityTabId,
  signal?: AbortSignal
): Promise<CporPaymentCandidate[]> {
  const res = await apiGet<{ items: CporPaymentCandidate[] }>(
    `/api/v1/cpor/payment-evidence/jobs/${jobId}/candidates?entity=${entity}`,
    { signal }
  );
  return res.items ?? [];
}

export function mapCporPaymentToken(args: {
  jobId: number;
  entity: 'customer' | 'distributor';
  token: string;
  dimId: number;
  createShellCase?: boolean;
}) {
  return apiPost(`/api/v1/cpor/payment-evidence/jobs/${args.jobId}/map-token`, {
    entity: args.entity,
    token: args.token,
    dim_id: args.dimId,
    create_shell_case: args.entity === 'customer' ? Boolean(args.createShellCase) : undefined,
  });
}

export function markCporPaymentShellCase(args: { jobId: number; caseCode: string; enabled: boolean }) {
  return apiPost(`/api/v1/cpor/payment-evidence/jobs/${args.jobId}/mark-shell-case`, {
    case_code: args.caseCode,
    enabled: args.enabled,
  });
}

export function applyCporPaymentJob(jobId: number) {
  return apiPost<{ upserted?: number; shell_cases_created?: number }>(
    `/api/v1/cpor/payment-evidence/jobs/${jobId}/apply`,
    { confirm: true }
  );
}

export function fetchCporPaymentFocus(code: string, signal?: AbortSignal) {
  return apiGet<{ focus_code?: string; focus_rows?: CporPaymentFocusRow[] }>(
    `/api/v1/cpor/payment-evidence/overlay?code=${encodeURIComponent(code)}`,
    { signal }
  );
}
