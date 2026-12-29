import { apiGet } from '@/lib/api';

import type { ImportJobPipelineProgress } from './importJobProgress.types';

/** GET the progress of a CPOR import: historical cases or payments (same shape as dsi-progress). */
export async function fetchCporHistoricalProgress(
  importJobId: number,
  signal?: AbortSignal,
  importer: 'historical-import' | 'payment-evidence' = 'historical-import'
): Promise<ImportJobPipelineProgress> {
  return apiGet<ImportJobPipelineProgress>(
    `/api/v1/cpor/${importer}/jobs/${importJobId}/progress`,
    { signal }
  );
}
