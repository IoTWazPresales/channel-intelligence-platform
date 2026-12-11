import { apiGet, apiPut } from '@/lib/api';

/** Column-mapping step for the two CPOR Import Centre types (existing CPOR routers). */

export type CporImportSlug = 'cpor_historical_cases' | 'cpor_payment_evidence';

export type CporMappingState = {
  job_id: number;
  template_slug: string;
  stage: string;
  status: string;
  editable: boolean;
  saved: boolean;
  profile_code?: string | null;
  profile_name?: string | null;
  sheets: { sheet: string; role: string; header_count: number }[];
  file_headers: string[];
  column_samples: Record<string, string[]>;
  draft: Record<string, string>;
  targets: { value: string; label: string; required: boolean }[];
  required_fields: string[];
  blocking_errors: { code: string; message: string }[];
};

function base(slug: CporImportSlug, jobId: number): string {
  return slug === 'cpor_historical_cases'
    ? `/api/v1/cpor/historical-import/jobs/${jobId}`
    : `/api/v1/cpor/payment-evidence/jobs/${jobId}`;
}

export function fetchCporMappingState(slug: CporImportSlug, jobId: number, signal?: AbortSignal) {
  return apiGet<CporMappingState>(`${base(slug, jobId)}/mapping-state`, { signal });
}

export function saveCporFieldMapping(slug: CporImportSlug, jobId: number, mapping: Record<string, string>) {
  return apiPut<CporMappingState>(`${base(slug, jobId)}/field-mapping`, { mapping });
}
