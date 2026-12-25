'use client';

import { Stack, Typography } from '@mui/material';

import { discoveryReason, type MatchingRun, useMatchingRuns } from './discoveryApi';

function time(value: string | null): string {
  const date = value ? new Date(value) : null;
  return date && !Number.isNaN(date.getTime())
    ? date.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
    : '';
}

/** One line on where a run stands. */
export function matchingRunText(run: MatchingRun): string {
  const parts: string[] = [];
  if (run.status === 'queued') parts.push('Waiting for its turn');
  else if (run.status === 'running') parts.push('Running');
  else if (run.status === 'waiting') parts.push(run.resume_at ? `Continues ${time(run.resume_at)}` : 'Continues later');
  else if (run.status === 'failed') parts.push('Stopped');
  else parts.push(`Finished ${time(run.finished_at)}`.trim());
  if (run.pages_total) parts.push(`${run.pages_done} of ${run.pages_total} pages checked`);
  parts.push(`${run.counts.linked ?? 0} linked`);
  parts.push(`${run.counts.review ?? 0} sent to review`);
  if (run.reason) parts.push(discoveryReason(run.reason));
  return parts.join(' · ');
}

/** The automatic matching runs. Read only: they start and continue by themselves. */
export function MatchingRuns() {
  const runs = useMatchingRuns();
  const items = runs.data?.items ?? [];
  return (
    <Stack spacing={0.5} data-testid="matching-runs">
      <Typography variant="subtitle2">Automatic matching</Typography>
      <Typography variant="caption" color="text.secondary">
        Starts after a site is confirmed, a listing is added without a product or an article code is confirmed, and in
        the daily run. Exact matches are linked; unclear ones wait below.
      </Typography>
      {runs.isError ? <Typography variant="body2">The matching runs could not be loaded.</Typography> : null}
      {runs.isSuccess && items.length === 0 ? <Typography variant="body2">No matching run yet.</Typography> : null}
      {items.map((run) => (
        <Typography key={`${run.customer_id}:${run.site_key}`} variant="body2" sx={{ overflowWrap: 'anywhere' }}>
          {run.customer_name} · {run.site_key}: {matchingRunText(run)}
        </Typography>
      ))}
    </Stack>
  );
}
