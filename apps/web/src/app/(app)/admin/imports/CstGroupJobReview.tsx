'use client';

import { Alert, Button, Link, MenuItem, Stack, TextField, Typography } from '@mui/material';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';

import { CanonicalColumnMappingPanel } from '@/features/import-mapping/CanonicalColumnMappingPanel';
import { apiGet, apiPost, safeDisplayError } from '@/lib/api';

import { CST_REQUIRED_COLUMN_GROUPS } from './CstBulkUploadDialog';
import { CstImportJobResolutionSection } from './CstImportJobResolutionSection';
import { CST_IMPORT_STEWARD_CONFIG, type CstMappingState } from './cstImportSteward.config';

export type CstGroupState = {
  feed_name: string;
  needs_layout?: boolean;
  layouts?: { sheet: string; header_row: number; columns: string[]; customer_columns: string[] }[];
  columns?: string[];
  sheet?: string;
  customer_column?: string;
  field_mapping?: Record<string, string>;
  samples?: Record<string, string[]>;
  report_week?: string | null;
  children?: { id: number; label: string }[];
  held_rows?: number;
};

export function CstGroupJobReview({
  jobId, group, running, progressLabel, error, onBack,
}: {
  jobId: number;
  group: CstGroupState;
  running: boolean;
  progressLabel?: string | null;
  error?: string | null;
  onBack: () => void;
}) {
  const qc = useQueryClient();
  const mapping = useQuery({
    queryKey: CST_IMPORT_STEWARD_CONFIG.mappingStateQueryKey(jobId),
    queryFn: ({ signal }) => apiGet<CstMappingState>(`/api/v1/imports/jobs/${jobId}/cst-mapping-state`, { signal }),
  });
  const [selectionDraft, setSelection] = useState<{
    sheet: string; header_row: number; customer_column: string;
  } | null>(null);
  const [draft, setDraft] = useState<Record<string, string> | null>(null);
  const [weekDraft, setWeekDraft] = useState<string | null>(null);
  const onlyLayout = group.layouts?.length === 1 ? group.layouts[0] : undefined;
  const selection = selectionDraft ?? {
    sheet: onlyLayout?.sheet ?? '',
    header_row: onlyLayout?.header_row ?? 1,
    customer_column: onlyLayout?.customer_columns.length === 1 ? onlyLayout.customer_columns[0] : '',
  };
  const layout = group.layouts?.find((item) => item.sheet === selection.sheet);
  const fields = draft ?? group.field_mapping ?? {};
  const reportWeek = weekDraft ?? group.report_week ?? '';
  const targets = Object.values(fields);
  const hasPeriodColumn = targets.includes('raw_period_ref');
  const missingFigures = CST_REQUIRED_COLUMN_GROUPS.some(({ anyOf }) => !anyOf.some((field) => targets.includes(field)));
  const ready = !missingFigures && (hasPeriodColumn || new Date(reportWeek).getUTCDay() === 1);
  const openCountKey = ['imports', 'cst-candidate-counts', jobId, 'group-open'];
  const open = useQuery({
    queryKey: openCountKey,
    queryFn: ({ signal }) => apiGet<{ total: number }>(
      `/api/v1/imports/jobs/${jobId}/cst-candidates?entity=customer&status=open&limit=1`, { signal }
    ),
    enabled: Boolean(group.columns && !group.children && !running),
  });
  const refreshJob = () => {
    void qc.invalidateQueries({ queryKey: ['import-job', jobId, 'cst'] });
    void qc.invalidateQueries({ queryKey: ['import-jobs'] });
    void qc.invalidateQueries({ queryKey: ['background-tasks-active'] });
  };
  const configure = useMutation({
    mutationFn: () => apiPost(`/api/v1/imports/jobs/${jobId}/cst-group-review`, selection),
    onSuccess: refreshJob,
  });
  const createJobs = useMutation({
    mutationFn: async () => {
      await apiPost(`/api/v1/imports/jobs/${jobId}/cst-group-review`, {
        field_mapping: fields,
        report_week: hasPeriodColumn ? null : reportWeek,
      });
      return apiPost(`/api/v1/imports/jobs/${jobId}/cst-load`, {});
    },
    onSuccess: refreshJob,
  });
  const requestError = configure.error ?? createJobs.error;

  return (
    <Stack spacing={2} data-testid="cst-group-job-review">
      <Typography variant="h6">{group.feed_name}</Typography>
      {running ? <Alert severity="info" role="status">{progressLabel || 'Preparing customer imports in the background.'}</Alert> : null}
      {error ? <Alert severity="error">{error}</Alert> : null}
      {requestError ? <Alert severity="error">{safeDisplayError(requestError)}</Alert> : null}
      {group.children ? (
        <Stack spacing={1}>
          <Typography variant="subtitle2">Customer imports</Typography>
          {group.children.map(({ id, label }) => <Link key={id} href={`/admin/imports?job=${id}`}>{label}</Link>)}
          {Boolean(group.held_rows) ? <Typography>{group.held_rows?.toLocaleString()} rows excluded by the customer review.</Typography> : null}
        </Stack>
      ) : !running && group.needs_layout ? (
        <>
          <Alert severity="warning">CIP needs help identifying the customer detail in this workbook.</Alert>
          {group.layouts?.length === 1 ? null : (
            <TextField select label="Detail worksheet" value={selection.sheet} onChange={(event) => {
              const item = group.layouts?.find((candidate) => candidate.sheet === event.target.value);
              if (item) setSelection({
                sheet: item.sheet, header_row: item.header_row,
                customer_column: item.customer_columns.length === 1 ? item.customer_columns[0] : '',
              });
            }}>
              {group.layouts?.map(({ sheet }) => <MenuItem key={sheet} value={sheet}>{sheet}</MenuItem>)}
            </TextField>
          )}
          {selection.sheet ? (
            <details open={!selection.customer_column || undefined}>
              <summary>{selection.customer_column ? `Customer column: ${selection.customer_column}` : 'Identify the customer column'}</summary>
              <Stack spacing={1} sx={{ pt: 1 }}>
                <TextField
                  type="number" label="Header row" value={selection.header_row}
                  onChange={(event) => setSelection({ ...selection, header_row: Number(event.target.value) })}
                />
                <TextField
                  label="Customer column heading" value={selection.customer_column}
                  onChange={(event) => setSelection({ ...selection, customer_column: event.target.value })}
                  helperText={layout?.columns.filter((name) => !name.startsWith('col_')).join(', ')}
                />
              </Stack>
            </details>
          ) : null}
          <Button
            variant="contained"
            disabled={!selection.sheet || !selection.customer_column.trim() || configure.isPending}
            onClick={() => configure.mutate()}
          >
            Read customer rows
          </Button>
        </>
      ) : !running && group.columns ? (
        <>
          <Alert severity="info">Confirm or ignore customer names below. CIP creates separate customer jobs for product and location review.</Alert>
          <CstImportJobResolutionSection key={jobId} importJobId={jobId} customerGroup />
          <details open={missingFigures || undefined}>
            <summary>Sell-through column mapping</summary>
            <CanonicalColumnMappingPanel
              testIdPrefix="cst-group-columns"
              fileHeaders={group.columns.filter((column) => column !== group.customer_column)}
              targetOptions={mapping.data?.targets ?? []}
              columnSamples={group.samples}
              draft={fields}
              onChange={setDraft}
              requiredGroups={CST_REQUIRED_COLUMN_GROUPS}
            />
          </details>
          {!hasPeriodColumn ? (
            <TextField
              type="date" size="small" label="Report week starting" value={reportWeek}
              onChange={(event) => setWeekDraft(event.target.value)}
              slotProps={{ inputLabel: { shrink: true } }}
              helperText="Choose the Monday for the report, or map a Period column."
            />
          ) : null}
          <Button
            variant="contained"
            disabled={!ready || open.data?.total !== 0 || createJobs.isPending}
            onClick={() => createJobs.mutate()}
          >
            Create customer imports
          </Button>
        </>
      ) : null}
      <Button onClick={onBack}>Back to upload</Button>
    </Stack>
  );
}
