import type { BackgroundTaskRecord } from './importJobProgress.types';

/**
 * Where a background-task menu row opens.
 * Shipment and every other Import Center job use `?job=`, which the imports page reads.
 * Distributor inventory stays on the mappings workspace.
 */
export function backgroundTaskHref(
  task: Pick<BackgroundTaskRecord, 'template_slug' | 'import_job_id'>
): string {
  if (task.template_slug === 'distributor_inventory') {
    return `/admin/mappings?import_job_id=${task.import_job_id}`;
  }
  return `/admin/imports?job=${task.import_job_id}`;
}
