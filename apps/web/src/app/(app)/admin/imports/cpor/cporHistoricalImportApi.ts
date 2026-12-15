import { apiGet, apiPost, apiUrl, parseApiErrorDetailText, authHeaders } from '@/lib/api';

import type {
  CporCandidatesPageResponse,
  CporEntityTabId,
  CporPlanClass,
  CporHistoricalSummary,
} from './cporHistoricalSteward.config';

export type CporDimPick =
  | { id: number; sku: string; name: string }
  | { id: number; customer_code: string; customer_name: string }
  | { id: number; distributor_code: string; distributor_name: string };

export function cporDimLabel(o: CporDimPick): string {
  if ('sku' in o) return `${o.sku} — ${o.name}`;
  if ('customer_code' in o) return `${o.customer_code} — ${o.customer_name}`;
  return `${o.distributor_code} — ${o.distributor_name}`;
}

export async function fetchCporHistoricalSummary(
  jobId: number,
  signal?: AbortSignal
): Promise<CporHistoricalSummary> {
  return apiGet<CporHistoricalSummary>(`/api/v1/cpor/historical-import/jobs/${jobId}/summary`, {
    signal,
  });
}

/** Build the server-paginated candidates URL — plan_class filters server-side (Unit C, S12/S9). */
export function buildCporHistoricalCandidatesUrl(
  jobId: number,
  entity: CporEntityTabId,
  skip: number,
  limit: number,
  planClass?: CporPlanClass | null
): string {
  const q = new URLSearchParams();
  q.set('entity', entity);
  q.set('skip', String(skip));
  q.set('limit', String(limit));
  if (planClass) q.set('plan_class', planClass);
  return `/api/v1/cpor/historical-import/jobs/${jobId}/candidates?${q.toString()}`;
}

export async function fetchCporHistoricalCandidates(
  jobId: number,
  entity: CporEntityTabId,
  opts: { skip: number; limit: number; planClass?: CporPlanClass | null },
  signal?: AbortSignal
): Promise<CporCandidatesPageResponse> {
  return apiGet<CporCandidatesPageResponse>(
    buildCporHistoricalCandidatesUrl(jobId, entity, opts.skip, opts.limit, opts.planClass),
    { signal }
  );
}

export async function mapCporHistoricalToken(args: {
  previousProduct?: { product_id: number; row_count: number };
  rememberCustomer?: boolean;
  jobId: number;
  entity: CporEntityTabId;
  token: string;
  dimId: number;
}): Promise<{ updated: number }> {
  return apiPost<{ updated: number }>(
    `/api/v1/cpor/historical-import/jobs/${args.jobId}/map-token`,
    {
      entity: args.entity, token: args.token, dim_id: args.dimId,
      ...(args.rememberCustomer ? { remember_customer: true } : {}),
      ...(args.previousProduct ? { previous_product: args.previousProduct } : {}),
    }
  );
}

export type ReviewedPartyMapping = { token: string; dim_id: number; row_count: number };

export async function bulkMapCporHistoricalTokens(args: {
  jobId: number;
  entity: 'customer' | 'distributor';
  reviewed: ReviewedPartyMapping[];
  rememberCustomer?: boolean;
} | {
  jobId: number;
  entity: CporEntityTabId;
  tokens: string[];
  dimId: number;
}): Promise<{ updated: number }> {
  if ('reviewed' in args) {
    return apiPost<{ updated: number }>(
      `/api/v1/cpor/historical-import/jobs/${args.jobId}/bulk-map-token`,
      { entity: args.entity, reviewed: args.reviewed, confirm: true,
        ...(args.rememberCustomer ? { remember_customer: true } : {}) }
    );
  }
  const tokens = args.tokens.map((t) => t.trim()).filter(Boolean);
  if (tokens.length === 0) return { updated: 0 };

  // Keep one transaction. A missing target must never trigger per-token retries.
  return apiPost<{ updated: number }>(
    `/api/v1/cpor/historical-import/jobs/${args.jobId}/bulk-map-token`,
    { entity: args.entity, tokens, dim_id: args.dimId }
  );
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
  jobId: number
): Promise<{ async: boolean; task_id: string | null }> {
  return apiPost<{ async: boolean; task_id: string | null }>(
    `/api/v1/cpor/historical-import/jobs/${jobId}/apply`,
    { confirm: true }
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
  const res = await apiGet<{
    items: Array<{ id: number; distributor_code: string; distributor_name: string }>;
  }>(`/api/v1/distributors?page=1&page_size=25&q=${encodeURIComponent(q)}`, { signal });
  return res.items ?? [];
}
