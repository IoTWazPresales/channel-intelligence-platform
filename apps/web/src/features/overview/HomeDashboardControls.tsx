'use client';

import { Button, Dialog, DialogActions, DialogContent, DialogTitle, MenuItem, TextField, Typography } from '@mui/material';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';

import { JOBS } from '@/features/administration/UsersWorkspace';
import { fetchTemplates } from '@/features/dashboards/builder/api';
import { dashboardListKey } from '@/features/dashboards/dashboardList';
import { useCurrentUser } from '@/features/shell/useCurrentUser';
import { apiGet, apiPost, apiPut, safeDisplayError } from '@/lib/api';

import { HOME_LAYOUT_URL, JOB_DEFAULTS_KEY, jobDefaultKey, type HomeLayoutDoc } from './homeDashboard';

type Option = { id: number; name: string };

export function homeLayoutQueryKey(me: { id?: string; tenant_id?: string | null } | null | undefined) {
  return ['me', 'ui-layout', me?.tenant_id ?? null, me?.id ?? null, 'dashboard.home'] as const;
}

/** The person's chosen home dashboard id, or null when they have not chosen one. */
export function useHomeDashboardId(): number | null {
  const { data: me } = useCurrentUser();
  const q = useQuery({
    queryKey: homeLayoutQueryKey(me),
    queryFn: ({ signal }) => apiGet<HomeLayoutDoc>(HOME_LAYOUT_URL, { signal }),
    enabled: Boolean(me?.id),
    retry: false,
    staleTime: 60_000,
  });
  const id = q.data?.value?.dashboard_id;
  return typeof id === 'number' ? id : null;
}

function useSetHome() {
  const qc = useQueryClient();
  const { data: me } = useCurrentUser();
  return async (id: number) => {
    await apiPut(HOME_LAYOUT_URL, { value: { dashboard_id: id } });
    await qc.invalidateQueries({ queryKey: homeLayoutQueryKey(me) });
  };
}

/** Which of my dashboards Overview shows (stored as my own UI layout, `dashboard.home`). */
export function HomeDashboardSelect({ dashboards, activeId }: { dashboards: Option[]; activeId: number | undefined }) {
  const setHome = useSetHome();
  const choose = useMutation({ mutationFn: setHome });
  if (!dashboards.length) return null;
  return (
    <>
      <TextField
        select
        size="small"
        label="Home dashboard"
        value={activeId ?? ''}
        InputLabelProps={{ shrink: true }}
        onChange={(e) => choose.mutate(Number(e.target.value))}
        sx={{ minWidth: 180 }}
        inputProps={{ 'data-testid': 'overview-home-select' }}
      >
        {dashboards.map((d) => (
          <MenuItem key={d.id} value={d.id}>
            {d.name}
          </MenuItem>
        ))}
      </TextField>
      {choose.isError ? (
        <Typography variant="caption" color="error" role="alert">
          {safeDisplayError(choose.error)}
        </Typography>
      ) : null}
    </>
  );
}

type JobDefaultOption = { job: string; jobLabel: string; key: string; title: string };

/** The tenant's job defaults (`dashboard.job_defaults`, job -> starter key) with each starter's title; mine first. */
export function jobDefaultOptions(
  settings: Record<string, unknown> | undefined,
  titles: Record<string, string>,
  myJob: string | null | undefined,
): JobDefaultOption[] {
  const map = settings?.[JOB_DEFAULTS_KEY];
  if (!map || typeof map !== 'object') return [];
  const out: JobDefaultOption[] = [];
  for (const [job, key] of Object.entries(map as Record<string, unknown>)) {
    if (typeof key !== 'string' || !key) continue;
    out.push({ job, jobLabel: JOBS.find((j) => j.value === job)?.label ?? job, key, title: titles[key] ?? key });
  }
  return out.sort((a, b) => Number(b.job === myJob) - Number(a.job === myJob) || a.jobLabel.localeCompare(b.jobLabel));
}

/**
 * Job default: the starter an admin set for each job (Settings -> Dashboards), my job's first and selected. Choosing
 * one, after a confirmation, adds a fresh copy of that starter and makes it my home; my current dashboards stay.
 */
export function JobDefaultSelect() {
  const qc = useQueryClient();
  const { data: me } = useCurrentUser();
  const setHome = useSetHome();
  const [pending, setPending] = useState<JobDefaultOption | null>(null);
  const settingsQ = useQuery({
    queryKey: ['tenant-settings'],
    queryFn: ({ signal }) => apiGet<{ settings: Record<string, unknown> }>('/api/v1/tenant-settings', { signal }),
    staleTime: 60_000,
    retry: false,
  });
  const templatesQ = useQuery({
    queryKey: ['dashboards', 'templates', 'titles'],
    queryFn: ({ signal }) => fetchTemplates(signal),
    staleTime: 5 * 60_000,
    retry: false,
  });
  const titles = Object.fromEntries((templatesQ.data?.items ?? []).map((t) => [t.key, t.title]));
  const options = jobDefaultOptions(settingsQ.data?.settings, titles, me?.job);
  const mine = jobDefaultKey(settingsQ.data?.settings, me?.job);
  const value = options.find((o) => o.job === me?.job && o.key === mine)?.job ?? '';
  const start = useMutation({
    mutationFn: async (o: JobDefaultOption) => {
      // A new copy of the starter; the current dashboard stays in the list (nothing is deleted).
      const created = await apiPost<{ id: number }>('/api/v1/dashboards/from-template', { key: o.key });
      await qc.invalidateQueries({ queryKey: dashboardListKey(me) });
      await setHome(created.id);
    },
    onSuccess: () => setPending(null),
  });

  return (
    <>
      <TextField
        select
        size="small"
        label="Job default"
        value={value}
        // The value always shows text ("None set" when empty), so the label sits in the outline's notch, never over it.
        InputLabelProps={{ shrink: true }}
        disabled={!options.length}
        title={options.length ? undefined : 'An admin sets a starter for each job in Settings -> Dashboards.'}
        onChange={(e) => setPending(options.find((o) => o.job === e.target.value) ?? null)}
        sx={{ minWidth: 200 }}
        SelectProps={{ displayEmpty: true, renderValue: (v) => (v ? options.find((o) => o.job === v)?.title ?? String(v) : options.length ? 'Choose a starter' : 'None set') }}
        inputProps={{ 'data-testid': 'overview-job-default' }}
      >
        {options.map((o) => (
          <MenuItem key={o.job} value={o.job}>
            {o.title} · {o.jobLabel}
            {o.job === me?.job ? ' (your job)' : ''}
          </MenuItem>
        ))}
      </TextField>
      <Dialog open={Boolean(pending)} onClose={() => setPending(null)} aria-labelledby="job-default-title">
        <DialogTitle id="job-default-title">Start from {pending?.title ?? 'this starter'}?</DialogTitle>
        <DialogContent>
          <Typography variant="body2">
            This adds a fresh copy of the {pending?.jobLabel ?? ''} starter dashboard and makes it your home. Your current dashboards stay in the list.
          </Typography>
          {start.isError ? (
            <Typography variant="body2" color="error" role="alert" sx={{ mt: 1 }}>
              {safeDisplayError(start.error)}
            </Typography>
          ) : null}
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setPending(null)}>Cancel</Button>
          <Button variant="contained" onClick={() => pending && start.mutate(pending)} disabled={start.isPending} data-testid="overview-job-default-confirm">
            Start from it
          </Button>
        </DialogActions>
      </Dialog>
    </>
  );
}
