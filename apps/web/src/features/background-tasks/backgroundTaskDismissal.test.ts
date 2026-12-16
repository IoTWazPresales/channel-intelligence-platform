import { describe, expect, it } from 'vitest';

import type { BackgroundTaskRecord } from './importJobProgress.types';
import { backgroundTaskResultKey, visibleBackgroundTasks } from './useGlobalBackgroundTasks';

function task(partial: Partial<BackgroundTaskRecord> & Pick<BackgroundTaskRecord, 'task_id' | 'status'>): BackgroundTaskRecord {
  return {
    import_job_id: 801,
    kind: 'shipment_import',
    label: 'Shipment import 801',
    ...partial,
  };
}

describe('background task dismissal identity', () => {
  const validation = task({
    task_id: 'shipment-done-801',
    status: 'succeeded',
    completed_at: '2026-12-16T10:00:00+00:00',
    phase_label: 'Review required',
  });
  const dsiFailed = task({
    task_id: 'failed-job-12',
    import_job_id: 12,
    kind: 'dsi_pipeline',
    label: 'Distributor import 12',
    status: 'failed',
    completed_at: '2026-12-16T09:00:00+00:00',
    phase_label: 'Failed',
  });

  it('hides the dismissed validation and still shows a later apply success', () => {
    const dismissed = new Set([backgroundTaskResultKey(validation)]);
    const applied = task({
      task_id: 'shipment-done-801',
      status: 'succeeded',
      completed_at: '2026-12-16T11:00:00+00:00',
      phase_label: 'Applied',
    });
    const visible = visibleBackgroundTasks([applied, dsiFailed], dismissed);
    expect(visible.map((row) => row.phase_label)).toEqual(['Applied', 'Failed']);
  });

  it('hides the dismissed validation and still shows a later apply failure', () => {
    const dismissed = new Set([backgroundTaskResultKey(validation)]);
    const failedApply = task({
      task_id: 'failed-job-801',
      status: 'failed',
      completed_at: '2026-12-16T11:05:00+00:00',
      phase_label: 'fact write failed',
    });
    expect(visibleBackgroundTasks([failedApply, dsiFailed], dismissed).map((row) => row.task_id)).toEqual([
      'failed-job-801',
      'failed-job-12',
    ]);
  });

  it('shows a successful retry after the apply failure was dismissed', () => {
    const failedApply = task({
      task_id: 'failed-job-801',
      status: 'failed',
      completed_at: '2026-12-16T11:05:00+00:00',
    });
    const dismissed = new Set([backgroundTaskResultKey(failedApply)]);
    const retried = task({
      task_id: 'shipment-done-801',
      status: 'succeeded',
      completed_at: '2026-12-16T11:20:00+00:00',
      phase_label: 'Applied',
    });
    expect(visibleBackgroundTasks([retried], dismissed)).toEqual([retried]);
  });

  it('shows a revalidation of the same job as a new result', () => {
    const dismissed = new Set([backgroundTaskResultKey(validation)]);
    const again = task({
      ...validation,
      completed_at: '2026-12-16T12:00:00+00:00',
      phase_label: 'Ready to apply',
    });
    expect(visibleBackgroundTasks([again], dismissed)).toEqual([again]);
  });

  it('does not bring back the same completion on a later poll', () => {
    const dismissed = new Set([backgroundTaskResultKey(validation)]);
    const repeat = task({ ...validation, phase_label: 'Ready to apply' });
    expect(visibleBackgroundTasks([repeat, dsiFailed], dismissed).map((row) => row.task_id)).toEqual([
      'failed-job-12',
    ]);
  });

  it('shows a second cancellation after the first was dismissed and the job was retried', () => {
    const firstCancel = task({
      task_id: 'failed-job-801',
      status: 'failed',
      completed_at: '2026-12-16T11:00:00+00:00',
      phase_label: 'Cancelled by user',
    });
    const dismissed = new Set([backgroundTaskResultKey(firstCancel)]);
    const retrying = task({
      task_id: 'celery-retry-801',
      status: 'running',
      phase_label: 'Writing shipment facts',
    });
    expect(visibleBackgroundTasks([retrying], dismissed)).toEqual([retrying]);
    const secondCancel = task({
      task_id: 'failed-job-801',
      status: 'failed',
      completed_at: '2026-12-16T11:30:00+00:00',
      phase_label: 'Cancelled by user',
    });
    expect(visibleBackgroundTasks([secondCancel], dismissed)).toEqual([secondCancel]);
  });

  it('leaves a running task visible when another result for that job was dismissed', () => {
    const dismissed = new Set([backgroundTaskResultKey(validation)]);
    const running = task({ task_id: 'celery-apply-801', status: 'running', phase_label: 'Writing shipment facts' });
    expect(visibleBackgroundTasks([running], dismissed)).toEqual([running]);
  });
});
