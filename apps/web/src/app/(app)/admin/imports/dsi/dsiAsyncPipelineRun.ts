'use client';

import type { QueryClient } from '@tanstack/react-query';

import { registerClientBackgroundTask } from '@/features/background-tasks/backgroundTaskRegistry';

/** Wire DSI validate/revalidate async dispatch to nav bell + imports page progress. */
export function notifyDsiAsyncPipelineStarted(
  qc: QueryClient,
  importJobId: number,
  options: {
    taskId?: string | null;
    onSetAsync?: (running: boolean) => void;
  }
): void {
  // Revalidation reuses the job ID. A previous terminal response must not
  // immediately stop this run's observer while its first request is in flight.
  void qc.resetQueries({ queryKey: ['dsi-async-validate-import-job', importJobId], exact: true });
  void qc.resetQueries({ queryKey: ['import-job-pipeline-progress', importJobId], exact: true });
  options.onSetAsync?.(true);
  void qc.invalidateQueries({ queryKey: ['background-tasks-active'] });
  const taskId =
    (options.taskId && String(options.taskId).trim()) || `dsi-pipeline-client-${importJobId}`;
  registerClientBackgroundTask({
    taskId,
    importJobId,
    kind: 'dsi_pipeline',
    label: `Validating DSI import ${importJobId}`,
  });
}
