import { apiGet, apiPost, apiUrl, parseApiErrorDetailText, authHeaders } from '@/lib/api';

import type {
  CporCandidatesPageResponse,
  CporEntityTabId,
  CporPlanClass,
  CporHistoricalSummary,
  CporMatchedName,
  CporUndoAnswer,
  CporVersionProduct,
  CporVersionRow,
} from './cporHistoricalSteward.config';

/** Historical cases and payments have the same matching calls, each under its own path. */
export type CporImporterId = 'historical' | 'payments';

export const cporJobPath = (importer: CporImporterId, jobId: number) =>
  `/api/v1/cpor/${importer === 'payments' ? 'payment-evidence' : 'historical-import'}/jobs/${jobId}`;

export type CporDimPick =
  | { id: number; sku: string; name: string }
  | { id: number; customer_code: string; customer_name: string }
  | { id: number; distributor_code: string; distributor_name: string }
  | { id: number; case_code: string; case_name: string | null; status: string; customer_name?: string | null };

export function cporDimLabel(o: CporDimPick): string {
  if ('sku' in o) return `${o.sku} — ${o.name}`;
  if ('customer_code' in o) return `${o.customer_code} — ${o.customer_name}`;
  if ('case_code' in o) {
    return [o.case_code, o.case_name === o.case_code ? null : o.case_name, o.customer_name, o.status].filter(Boolean).join(' · ');
  }
  return `${o.distributor_code} — ${o.distributor_name}`;
}

export async function fetchCporHistoricalSummary(
  jobId: number,
  signal?: AbortSignal,
  importer: CporImporterId = 'historical'
): Promise<CporHistoricalSummary> {
  return apiGet<CporHistoricalSummary>(`${cporJobPath(importer, jobId)}/summary`, { signal });
}

/** Build the server-paginated candidates URL — plan_class filters server-side (Unit C, S12/S9). */
export function buildCporHistoricalCandidatesUrl(
  jobId: number,
  entity: CporEntityTabId,
  skip: number,
  limit: number,
  planClass?: CporPlanClass | null,
  revision?: string,
  importer: CporImporterId = 'historical',
  search?: string
): string {
  const q = new URLSearchParams();
  q.set('entity', entity);
  q.set('skip', String(skip));
  q.set('limit', String(limit));
  if (planClass) q.set('plan_class', planClass);
  if (revision) q.set('revision', revision);
  if (search) q.set('q', search);
  return `${cporJobPath(importer, jobId)}/candidates?${q.toString()}`;
}

export async function fetchCporHistoricalCandidates(
  jobId: number,
  entity: CporEntityTabId,
  opts: { skip: number; limit: number; planClass?: CporPlanClass | null; revision?: string; search?: string },
  signal?: AbortSignal,
  importer: CporImporterId = 'historical'
): Promise<CporCandidatesPageResponse> {
  return apiGet<CporCandidatesPageResponse>(
    buildCporHistoricalCandidatesUrl(jobId, entity, opts.skip, opts.limit, opts.planClass, opts.revision, importer, opts.search),
    { signal }
  );
}

export async function mapCporHistoricalToken(args: {
  previousProduct?: { product_id: number; row_count: number };
  rememberName?: boolean;
  jobId: number;
  entity: CporEntityTabId;
  token: string;
  dimId: number;
}): Promise<{ updated: number }> {
  return apiPost<{ updated: number }>(
    `/api/v1/cpor/historical-import/jobs/${args.jobId}/map-token`,
    {
      entity: args.entity, token: args.token, dim_id: args.dimId,
      ...(args.rememberName ? { remember_name: true } : {}),
      ...(args.previousProduct ? { previous_product: args.previousProduct } : {}),
    }
  );
}

export type ReviewedPartyMapping = { token: string; dim_id: number; row_count: number };

/** Review suggestions: each confirmed name to its own master, all of them or none. */
export async function mapReviewedCporNames(args: {
  jobId: number;
  entity: 'customer' | 'distributor';
  reviewed: ReviewedPartyMapping[];
  rememberName?: boolean;
  importer?: CporImporterId;
}): Promise<{ updated: number }> {
  return apiPost<{ updated: number }>(
    `${cporJobPath(args.importer ?? 'historical', args.jobId)}/bulk-map-token`,
    { entity: args.entity, reviewed: args.reviewed, confirm: true,
      ...(args.rememberName ? { remember_name: true } : {}) }
  );
}

/** The products that share one name, and every open row of it with the version suggested and why. */
export async function fetchCporProductVersions(
  jobId: number,
  token: string,
  signal?: AbortSignal
): Promise<{ token: string; products: CporVersionProduct[]; most_suggested: number | null; rows: CporVersionRow[] }> {
  return apiGet(
    `/api/v1/cpor/historical-import/jobs/${jobId}/product-versions?token=${encodeURIComponent(token)}`,
    { signal }
  );
}

export type CporVersionChoiceInput = {
  token: string;
  product_id: number;
  line_ids: number[];
  /** Of these rows, how many have a suggestion for another version, as shown. */
  other_rows?: number;
};

/** A person's versions for exactly the rows they saw. The server saves all of them or none. */
export async function chooseCporProductVersions(args: {
  jobId: number;
  choices: CporVersionChoiceInput[];
  /** Of the list the choices were shown in. The server refuses them when it is no longer current. */
  revision?: string;
}): Promise<{ updated: number }> {
  return apiPost(`/api/v1/cpor/historical-import/jobs/${args.jobId}/product-versions/choose`, {
    choices: args.choices, confirm: true, ...(args.revision ? { revision: args.revision } : {}),
  });
}

export async function undoCporProductVersions(args: {
  jobId: number;
  batch: string;
}): Promise<{ undone: number }> {
  return apiPost(`/api/v1/cpor/historical-import/jobs/${args.jobId}/product-versions/undo`, {
    batch: args.batch, confirm: true,
  });
}

const matchedPath = (jobId: number, importer: CporImporterId = 'historical') => `${cporJobPath(importer, jobId)}/matched-names`;

/** What people matched in this job and can set back to open, newest first. */
export async function fetchCporMatchedNames(
  jobId: number,
  signal?: AbortSignal,
  importer?: CporImporterId
): Promise<{ names: CporMatchedName[] }> {
  return apiGet(matchedPath(jobId, importer), { signal });
}

export async function previewCporUndo(jobId: number, keys: string[], importer?: CporImporterId): Promise<CporUndoAnswer> {
  return apiPost(`${matchedPath(jobId, importer)}/undo-preview`, { keys });
}

export async function undoCporMatches(args: {
  jobId: number;
  keys: string[];
  /** Rows per match as the preview showed them: one that changed since is left alone. */
  expectedRows: Record<string, number>;
  forget: string[];
  importer?: CporImporterId;
}): Promise<CporUndoAnswer> {
  return apiPost(`${matchedPath(args.jobId, args.importer)}/undo`, {
    keys: args.keys, expected_rows: args.expectedRows, forget: args.forget,
  });
}

export async function validateCporHistoricalJob(
  jobId: number
): Promise<{ async: boolean; task_id: string | null }> {
  const res = await fetch(apiUrl(`/api/v1/cpor/historical-import/jobs/${jobId}/validate`), {
    method: 'POST',
    headers: authHeaders(),
    body: '{}',
    cache: 'no-store',
  });
  if (res.status === 404) {
    const processRes = await fetch(apiUrl(`/api/v1/imports/jobs/${jobId}/process`), {
      method: 'POST',
      headers: authHeaders(),
      body: '{}',
      cache: 'no-store',
    });
    if (!processRes.ok) {
      const text = await processRes.text();
      throw new Error(text.trim() || `Process failed (${processRes.status})`);
    }
    return (await processRes.json()) as { async: boolean; task_id: string | null };
  }
  if (!res.ok) {
    const text = await res.text();
    throw new Error(text.trim() || `Validate failed (${res.status})`);
  }
  return (await res.json()) as { async: boolean; task_id: string | null };
}

export async function applyCporHistoricalJob(
  jobId: number,
  revision: string | undefined
): Promise<{ async: boolean; task_id: string | null }> {
  return apiPost<{ async: boolean; task_id: string | null }>(
    `/api/v1/cpor/historical-import/jobs/${jobId}/apply`,
    { confirm: true, revision }
  );
}

export async function fetchCporDimOptions(
  entity: CporEntityTabId,
  q: string,
  signal: AbortSignal
): Promise<CporDimPick[]> {
  if (entity === 'product') {
    const res = await apiGet<{ items: Array<{ id: number; sku: string; name: string }> }>(
      `/api/v1/products?page=1&page_size=25&q=${encodeURIComponent(q)}`,
      { signal }
    );
    return res.items ?? [];
  }
  if (entity === 'customer') {
    const res = await apiGet<{
      items: Array<{ id: number; customer_code: string; customer_name: string }>;
    }>(`/api/v1/customers?page=1&page_size=25&q=${encodeURIComponent(q)}`, { signal });
    return res.items ?? [];
  }
  if (entity === 'case') {
    const res = await apiGet<{ items: Array<Extract<CporDimPick, { case_code: string }>> }>(
      `/api/v1/cpor/cases?page=1&page_size=25&q=${encodeURIComponent(q)}`,
      { signal }
    );
    return res.items ?? [];
  }
  const res = await apiGet<{
    items: Array<{ id: number; distributor_code: string; distributor_name: string }>;
  }>(`/api/v1/distributors?page=1&page_size=25&q=${encodeURIComponent(q)}`, { signal });
  return res.items ?? [];
}
