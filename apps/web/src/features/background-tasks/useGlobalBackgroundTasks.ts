'use client';

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useState } from 'react';

import { fetchBackgroundTasksList } from './fetchImportJobProgress';
import { cancelImportJob, retryImportJob } from './importJobTaskControl';
import { useBackgroundTaskRegistry } from './backgroundTaskRegistry';
import type { BackgroundTaskRecord } from './importJobProgress.types';

const POLL_MS = 3000;
/** Do not show client-only tasks as fake Queued after this age if the server never picked them up. */
const CLIENT_ORPHAN_STALE_MS = 90_000;

/** One finished attempt. `completed_at` changes when that job finishes again; the label does not. */
export function backgroundTaskResultKey(task: {
  task_id: string;
  completed_at?: string | null;
}): string {
  return `${task.task_id}|${task.completed_at ?? ''}`;
}

/** Hide only the dismissed result. A later failure or success of the same job stays visible. */
export function visibleBackgroundTasks(
  tasks: BackgroundTaskRecord[],
  dismissedResultKeys: ReadonlySet<string>
): BackgroundTaskRecord[] {
  return tasks.filter((task) => {
    if (task.status !== 'failed' && task.status !== 'succeeded') return true;
    return !dismissedResultKeys.has(backgroundTaskResultKey(task));
  });
}

function mergeTasks(
  server: BackgroundTaskRecord[],
  client: ReturnType<typeof useBackgroundTaskRegistry.getState>['clientTasks']
): BackgroundTaskRecord[] {
  const byId = new Map<string, BackgroundTaskRecord>();
  for (const t of server) {
    byId.set(t.task_id, t);
  }
  const now = Date.now();
  const settledJobIds = new Set(
    server.filter((t) => t.status === 'succeeded' || t.status === 'failed').map((t) => t.import_job_id)
  );
  for (const c of Object.values(client)) {
    if (byId.has(c.taskId)) continue;
    if (settledJobIds.has(c.importJobId)) continue;
    if (now - c.registeredAt > CLIENT_ORPHAN_STALE_MS) continue;
    byId.set(c.taskId, {
        task_id: c.taskId,
        import_job_id: c.importJobId,
        kind: c.kind,
        label: c.label,
        status: 'running',
        phase: 'queued',
        phase_label: 'Queued',
        current_row: 0,
        total_rows: 0,
        pct: 0,
      });
  }
  return [...byId.values()].sort((a, b) => b.import_job_id - a.import_job_id);
}

function shouldPollBackgroundTasks(
  serverTasks: BackgroundTaskRecord[] | undefined,
  activeCount: number,
  clientTaskCount: number,
  cancellingCount: number
): number | false {
  if (cancellingCount > 0) return POLL_MS;
  if (activeCount > 0 || clientTaskCount > 0) return POLL_MS;
  const tasks = serverTasks ?? [];
  if (tasks.length === 0) return false;
  const hasFailed = tasks.some((t) => t.status === 'failed');
  return hasFailed ? 15000 : false;
}

/** Global poll of import Celery tasks (any page). Stops when nothing is in flight or failed. */
export function useGlobalBackgroundTasks() {
  const qc = useQueryClient();
  const clientTasks = useBackgroundTaskRegistry((s) => s.clientTasks);
  const removeClient = useBackgroundTaskRegistry((s) => s.removeTask);
  const clearOlder = useBackgroundTaskRegistry((s) => s.clearOlderThan);
  const clientTaskCount = Object.keys(clientTasks).length;
  const [cancellingJobIds, setCancellingJobIds] = useState<Set<number>>(() => new Set());
  const [dismissedResultKeys, setDismissedResultKeys] = useState<Set<string>>(() => new Set());

  const listQuery = useQuery({
    queryKey: ['background-tasks-active'],
    queryFn: ({ signal }) => fetchBackgroundTasksList(signal),
    refetchInterval: (query) => {
      const data = query.state.data;
      const active = data?.active_count ?? data?.tasks.filter((t) => t.status === 'running').length ?? 0;
      return shouldPollBackgroundTasks(data?.tasks, active, clientTaskCount, cancellingJobIds.size);
    },
    refetchOnWindowFocus: (query) => {
      const data = query.state.data;
      const active = data?.active_count ?? 0;
      return active > 0 || clientTaskCount > 0 || cancellingJobIds.size > 0;
    },
    staleTime: 5000,
  });

  const merged = useMemo(() => {
    const base = mergeTasks(listQuery.data?.tasks ?? [], clientTasks);
    return visibleBackgroundTasks(base, dismissedResultKeys);
  }, [listQuery.data?.tasks, clientTasks, dismissedResultKeys]);

  const activeCount = useMemo(
    () => merged.filter((t) => t.status === 'running' || cancellingJobIds.has(t.import_job_id)).length,
    [merged, cancellingJobIds]
  );

  useEffect(() => {
    for (const t of listQuery.data?.tasks ?? []) {
      if (t.status === 'running' || t.status === 'failed' || t.status === 'succeeded') removeClient(t.task_id);
    }
  }, [listQuery.data?.tasks, removeClient]);

  useEffect(() => {
    const stale = Object.values(clientTasks).filter(
      (c) => Date.now() - c.registeredAt > CLIENT_ORPHAN_STALE_MS
    );
    for (const c of stale) removeClient(c.taskId);
  }, [clientTasks, listQuery.dataUpdatedAt, removeClient]);

  useEffect(() => {
    clearOlder(30 * 60 * 1000);
  }, [clearOlder, listQuery.dataUpdatedAt]);

  const cancelMutation = useMutation({
    mutationFn: (importJobId: number) => cancelImportJob(importJobId),
    onMutate: (importJobId) => {
      setCancellingJobIds((prev) => new Set(prev).add(importJobId));
    },
    onSettled: (_data, _err, importJobId) => {
      setCancellingJobIds((prev) => {
        const next = new Set(prev);
        next.delete(importJobId);
        return next;
      });
      void qc.invalidateQueries({ queryKey: ['background-tasks-active'] });
      void qc.invalidateQueries({ queryKey: ['import-job', importJobId] });
      void qc.invalidateQueries({ queryKey: ['dsi-async-validate-import-job', importJobId] });
      void qc.invalidateQueries({ queryKey: ['dsi-mapping-state', importJobId] });
      void qc.invalidateQueries({ queryKey: ['import-job-rows', importJobId] });
    },
  });

  const retryMutation = useMutation({
    mutationFn: (importJobId: number) => retryImportJob(importJobId),
    onSuccess: (data) => {
      if (data.task_id) {
        const shipment = data.kind === 'shipment_import';
        useBackgroundTaskRegistry.getState().registerTask({
          taskId: data.task_id,
          importJobId: data.job_id,
          kind: shipment ? 'shipment_import' : 'dsi_pipeline',
          label: shipment ? `Shipment import ${data.job_id}` : `Import job ${data.job_id}`,
        });
      }
      void qc.invalidateQueries({ queryKey: ['background-tasks-active'] });
      void qc.invalidateQueries({ queryKey: ['import-job', data.job_id] });
      void qc.invalidateQueries({ queryKey: ['dsi-async-validate-import-job', data.job_id] });
      void qc.invalidateQueries({ queryKey: ['dsi-mapping-state', data.job_id] });
      void qc.invalidateQueries({ queryKey: ['import-job-rows', data.job_id] });
    },
  });

  const dismissTask = useCallback(
    (task: BackgroundTaskRecord) => {
      if (task.status === 'failed' || task.status === 'succeeded') {
        const key = backgroundTaskResultKey(task);
        setDismissedResultKeys((prev) => new Set(prev).add(key));
      } else {
        removeClient(task.task_id);
      }
      void qc.invalidateQueries({ queryKey: ['background-tasks-active'] });
    },
    [qc, removeClient]
  );

  const cancelTask = useCallback(
    async (task: BackgroundTaskRecord) => {
      if (task.status !== 'running') {
        dismissTask(task);
        return;
      }
      await cancelMutation.mutateAsync(task.import_job_id);
    },
    [cancelMutation, dismissTask]
  );

  const retryTask = useCallback(
    async (task: BackgroundTaskRecord) => {
      await retryMutation.mutateAsync(task.import_job_id);
    },
    [retryMutation]
  );

  const isCancelling = useCallback(
    (importJobId: number) => cancellingJobIds.has(importJobId),
    [cancellingJobIds]
  );

  return {
    tasks: merged,
    activeCount,
    isLoading: listQuery.isLoading,
    isError: listQuery.isError,
    refetch: listQuery.refetch,
    dismissTask,
    cancelTask,
    retryTask,
    isCancelling,
    cancelMutation,
    retryMutation,
  };
}
