'use client';

import { Alert, Button, Stack, Typography } from '@mui/material';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiGet, apiPost, safeDisplayError } from '@/lib/api';

import { CstImportJobResolutionSection } from './CstImportJobResolutionSection';
import { invalidateCstImportStewardQueries } from './cstImportSteward.config';

export type CstGroupState = {
  feed_name: string;
  staged_key?: string;
  layout_confirmed?: boolean;
  children?: { id: number; label: string }[];
  children_validated?: boolean;
  applied?: boolean;
  held_rows?: number;
  rows_applied?: number;
};

export function CstGroupJobReview({
  jobId, group, running, progressLabel, error, onBack, onConfigure,
}: {
  jobId: number;
  group: CstGroupState;
  running: boolean;
  progressLabel?: string | null;
  error?: string | null;
  onBack: () => void;
  onConfigure: () => void;
}) {
  const qc = useQueryClient();
  const readyForSteward = Boolean(group.staged_key && (group.layout_confirmed || group.children));
  const open = useQuery({
    queryKey: ['imports', 'cst-candidate-counts', jobId, 'group-open'],
    queryFn: ({ signal }) => apiGet<{ total: number }>(
      `/api/v1/imports/jobs/${jobId}/cst-candidates?entity=customer&status=open&limit=1`, { signal }
    ),
    enabled: readyForSteward && !group.children_validated && !running,
  });
  const submit = useMutation({
    mutationFn: () => apiPost(`/api/v1/imports/jobs/${jobId}/cst-load`, {
      apply_group: Boolean(group.children_validated),
    }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['import-job', jobId, 'cst'] });
      void qc.invalidateQueries({ queryKey: ['import-jobs'] });
      void qc.invalidateQueries({ queryKey: ['background-tasks-active'] });
      invalidateCstImportStewardQueries(qc, jobId);
    },
  });

  return (
    <Stack spacing={2} data-testid="cst-group-job-review">
      <Typography variant="h6">{group.feed_name}</Typography>
      {running ? <Alert severity="info" role="status">{progressLabel || 'Processing the import in the background.'}</Alert> : null}
      {error ? <Alert severity="error">{error}</Alert> : null}
      {submit.error ? <Alert severity="error">{safeDisplayError(submit.error)}</Alert> : null}
      {!running && readyForSteward ? (
        <>
          {group.children_validated ? (
            <Alert severity={group.applied ? 'success' : 'info'}>
              {group.applied
                ? `${(group.rows_applied ?? 0).toLocaleString()} rows applied.`
                : 'Review products and locations for the assigned customers, then apply the matched rows.'}
              {group.held_rows ? ` ${group.held_rows.toLocaleString()} rows were excluded in customer review.` : ''}
            </Alert>
          ) : (
            <Alert severity="info">Review the Customers tab first. Validating the assigned rows brings their product and location candidates into this job.</Alert>
          )}
          <CstImportJobResolutionSection key={jobId} importJobId={jobId} customerGroup />
          <Button
            variant="contained"
            disabled={submit.isPending || (!group.children_validated && open.data?.total !== 0)}
            onClick={() => submit.mutate()}
          >
            {group.children_validated ? 'Apply matched rows' : 'Validate assigned rows'}
          </Button>
        </>
      ) : null}
      {!running && !readyForSteward ? (
        <Button variant="contained" onClick={onConfigure}>Finish upload layout</Button>
      ) : null}
      <Button onClick={onBack}>Back to upload</Button>
    </Stack>
  );
}
