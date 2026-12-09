'use client';

import { Alert, Button, LinearProgress, MenuItem, Stack, TextField, Typography } from '@mui/material';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';

import {
  CanonicalColumnMappingPanel,
  type CanonicalRequiredGroup,
  type CanonicalTargetOption,
} from '@/features/import-mapping/CanonicalColumnMappingPanel';
import { apiGet, apiPost, safeDisplayError } from '@/lib/api';

type GroupPreview = {
  sheet: string;
  header_row: number;
  columns: string[];
  samples: Record<string, string[]>;
  customer_column: string | null;
  field_mapping: Record<string, string>;
  targets: CanonicalTargetOption[];
};

type LayoutJob = {
  status: string;
  error_summary?: string | null;
  staged_metadata?: {
    cst_group_intake?: {
      sheets?: string[];
      layouts?: { sheet: string }[];
      preferred_sheet?: string;
      staged_key?: string;
      sheet?: string;
      header_row?: number;
      customer_column?: string;
      field_mapping?: Record<string, string>;
      report_week?: string;
    };
  };
};

export function CstGroupUploadLayout({
  jobId, requiredGroups, onReady,
}: {
  jobId: number;
  requiredGroups: CanonicalRequiredGroup[];
  onReady: () => void;
}) {
  const qc = useQueryClient();
  const jobKey = ['import-job', jobId, 'cst'];
  const job = useQuery({
    queryKey: jobKey,
    queryFn: ({ signal }) => apiGet<LayoutJob>(`/api/v1/imports/jobs/${jobId}`, { signal }),
    refetchInterval: (query) => ['pending', 'running'].includes(query.state.data?.status ?? '') ? 1500 : false,
  });
  const group = job.data?.staged_metadata?.cst_group_intake;
  const sheets = group?.sheets ?? group?.layouts?.map(({ sheet }) => sheet) ?? [];
  const [selectedSheet, setSelectedSheet] = useState<string | null>(null);
  const [headerRow, setHeaderRow] = useState('');
  const [preview, setPreview] = useState<GroupPreview | null>(null);
  const [customerColumn, setCustomerColumn] = useState('');
  const [editCustomerColumn, setEditCustomerColumn] = useState(false);
  const [draft, setDraft] = useState<Record<string, string>>({});
  const [week, setWeek] = useState('');
  const suggestedSheet = group?.sheet || group?.preferred_sheet || (sheets.length === 1 ? sheets[0] : '');
  const sheet = selectedSheet ?? (sheets.includes(suggestedSheet) ? suggestedSheet : '');
  const check = useMutation({
    mutationFn: () => {
      const params = new URLSearchParams({ sheet });
      if (headerRow) params.set('header_row', headerRow);
      else if (group?.staged_key && group.header_row) params.set('header_row', String(group.header_row));
      return apiGet<GroupPreview>(`/api/v1/imports/jobs/${jobId}/cst-group-columns?${params}`);
    },
    onSuccess: (data) => {
      setPreview(data);
      setCustomerColumn(group?.staged_key ? group.customer_column ?? '' : data.customer_column ?? '');
      setEditCustomerColumn(false);
      setDraft(group?.staged_key ? group.field_mapping ?? data.field_mapping : data.field_mapping);
      setWeek(group?.report_week ?? '');
    },
  });
  const fieldMapping = Object.fromEntries(Object.entries(draft).filter(([column]) => column !== customerColumn));
  const targets = Object.values(fieldMapping);
  const hasPeriod = targets.includes('raw_period_ref');
  const hasRequiredFields = requiredGroups.every(({ anyOf }) => anyOf.some((field) => targets.includes(field)));
  const save = useMutation({
    mutationFn: () => apiPost(`/api/v1/imports/jobs/${jobId}/cst-group-review`, {
      ...(group?.staged_key ? {} : { sheet, header_row: preview?.header_row, customer_column: customerColumn }),
      field_mapping: fieldMapping,
      report_week: hasPeriod ? null : week,
    }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: jobKey });
      void qc.invalidateQueries({ queryKey: ['import-jobs'] });
      onReady();
    },
  });
  const busy = check.isPending || save.isPending;
  const waiting = job.isLoading || ['pending', 'running'].includes(job.data?.status ?? '');
  const error = save.error ?? check.error ?? job.error;

  return (
    <Stack spacing={2} data-testid="cst-group-upload-layout">
      {waiting ? <LinearProgress aria-label="Listing worksheets" /> : null}
      {error ? <Alert severity="error">{safeDisplayError(error)}</Alert> : null}
      {job.data?.error_summary ? <Alert severity="error">{job.data.error_summary}</Alert> : null}
      {sheets.length ? (
        <>
          <TextField select size="small" label="Worksheet" value={sheet} disabled={busy || Boolean(group?.staged_key)}
            onChange={(event) => {
              setSelectedSheet(event.target.value);
              setHeaderRow('');
              setPreview(null);
            }}>
            {sheets.map((name) => <MenuItem key={name} value={name}>{name}</MenuItem>)}
          </TextField>
          <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
            <Button variant="outlined" disabled={!sheet || waiting || busy} onClick={() => check.mutate()}>
              Check column layouts
            </Button>
            {sheet && !group?.staged_key ? (
              <details>
                <summary>Different header row?</summary>
                <TextField size="small" type="number" label="Header row" value={headerRow}
                  placeholder={preview ? String(preview.header_row) : undefined}
                  onChange={(event) => { setHeaderRow(event.target.value); setPreview(null); }}
                />
              </details>
            ) : null}
          </Stack>
        </>
      ) : null}
      {check.isPending ? <LinearProgress aria-label="Checking columns" /> : null}
      {preview && preview.sheet === sheet ? (
        <>
          {(preview.customer_column && !editCustomerColumn) || group?.staged_key ? (
            <Stack direction="row" spacing={1} alignItems="center">
              <Typography variant="body2">Customer column · {customerColumn}</Typography>
              {!group?.staged_key ? (
                <Button size="small" onClick={() => setEditCustomerColumn(true)}>Change</Button>
              ) : null}
            </Stack>
          ) : (
            <TextField select size="small" label="Customer column" value={customerColumn}
              onChange={(event) => setCustomerColumn(event.target.value)}>
              {preview.columns.map((column) => <MenuItem key={column} value={column}>{column}</MenuItem>)}
            </TextField>
          )}
          <CanonicalColumnMappingPanel
            testIdPrefix="cst-group-columns"
            fileHeaders={preview.columns.filter((column) => column !== customerColumn)}
            columnSamples={preview.samples}
            targetOptions={preview.targets}
            draft={fieldMapping}
            onChange={setDraft}
            requiredGroups={requiredGroups}
          />
          {!hasPeriod ? (
            <TextField
              size="small" type="date" label="Report week starting" value={week}
              onChange={(event) => setWeek(event.target.value)}
              slotProps={{ inputLabel: { shrink: true } }}
              helperText="Choose the Monday for this report, or map a Period column."
            />
          ) : null}
          <Button variant="contained" onClick={() => save.mutate()}
            disabled={busy || !customerColumn || !hasRequiredFields || (!hasPeriod && new Date(week).getUTCDay() !== 1)}>
            Validate file
          </Button>
        </>
      ) : null}
    </Stack>
  );
}
