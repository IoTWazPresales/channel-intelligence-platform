'use client';

import CloudUploadOutlinedIcon from '@mui/icons-material/CloudUploadOutlined';
import DeleteOutlineIcon from '@mui/icons-material/DeleteOutline';
import {
  Alert,
  Autocomplete,
  Box,
  Button,
  Chip,
  createFilterOptions,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  IconButton,
  LinearProgress,
  MenuItem,
  Link,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableRow,
  TextField,
  Typography,
} from '@mui/material';
import { useMutation, useQueries, useQuery, useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import { fetchDsiImportPipelineProgress } from '@/features/background-tasks/fetchImportJobProgress';
import type { ImportJobPipelineProgress } from '@/features/background-tasks/importJobProgress.types';
import { apiGet, apiPatch, apiPostFormData, safeDisplayError } from '@/lib/api';
import {
  CanonicalColumnMappingPanel,
  type CanonicalRequiredGroup,
  type CanonicalTargetOption,
} from '@/features/import-mapping/CanonicalColumnMappingPanel';

import {
  appendCstUploadOptions,
  CstUploadOptionsFields,
  EMPTY_CST_UPLOAD_OPTIONS,
  suggestYearFromNames,
  type CstUploadOptions,
} from './CstUploadOptions';

const ACCEPT =
  '.csv,.xlsx,.xlsm,.xls,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,application/vnd.ms-excel.sheet.macroEnabled.12,application/vnd.ms-excel,text/csv';

const ALLOWED_EXT = ['.csv', '.xlsx', '.xlsm', '.xls'];

export type ReportingCustomer = {
  id: number;
  name: string;
  code?: string;
  layout_count?: number;
};

const filterCustomers = createFilterOptions<ReportingCustomer>({
  limit: 50,
  stringify: (customer) => [customer.name, customer.code].filter(Boolean).join(' '),
});

export type SavedLayout = {
  id: number;
  customer_id: number;
  name: string;
  headers: string[];
  report_structure_type: string;
  is_hidden: boolean;
};

type FileLayoutInfo = {
  /** Position of the file in the upload (two files may share a name). */
  index?: number;
  filename: string;
  readable: boolean;
  unreadable_reason?: string | null;
  columns: string[];
  layout_signature: string | null;
  layout: {
    id: number;
    name: string;
    /** The layout maps the older single product column (it keeps loading as before). */
    legacy_product_slot?: boolean;
    /** What the layout maps today, by this file's headers. */
    mapping?: Record<string, string>;
  } | null;
  similar_layout?: { id: number; name: string } | null;
  detected_mapping: Record<string, string>;
  samples: Record<string, string[]>;
  /** Rows of the file read for the examples (the read stops once every column has three, or at 50,000). */
  sample_rows_scanned?: number | null;
  /** The file ended within those rows. */
  samples_whole_file?: boolean | null;
  /** Columns with no value in the rows read. */
  empty_sample_columns?: string[];
};

type BatchProposeResponse = {
  group_count: number;
  file_count: number;
  customer_id?: number;
  files?: FileLayoutInfo[];
  targets?: CanonicalTargetOption[];
  group?: {
    sheets: string[];
    sheet?: string;
    header_row?: number;
    customer_column?: string;
    digest?: string;
    columns?: string[];
    samples?: Record<string, string[]>;
    detected_mapping?: Record<string, string>;
    groups?: { token: string; name: string; rows: number; customer_id: number | null }[];
  };
};

type BatchJobResult = {
  outcome: 'created' | 'error';
  import_job_id?: number;
  status?: string | null;
  stage?: string | null;
  /** The worker task reading the job (the upload returns before the file is read). */
  task_id?: string | null;
  filenames: string[];
  file_count?: number;
  layouts?: { id: number; name: string }[];
  error?: string;
};

type BatchJobsResponse = {
  group_count: number;
  jobs: BatchJobResult[];
  held_rows?: number;
};

type UploadJobDetail = {
  id: number;
  status?: string | null;
  stage?: string | null;
  error_summary?: string | null;
};

/** Progress of one uploaded job; ``job`` is set once the worker has finished with it. */
type UploadJobPoll = { progress: ImportJobPipelineProgress; job: UploadJobDetail | null };

const UPLOAD_POLL_MS = 1500;

/** The worker reads, checks and loads each job after the upload returns: follow it until it finishes. */
async function pollUploadJob(jobId: number, signal?: AbortSignal): Promise<UploadJobPoll> {
  const progress = await fetchDsiImportPipelineProgress(jobId, signal);
  const phase = String(progress.phase ?? '').trim();
  if (phase === 'complete' || phase === 'failed') {
    const job = await apiGet<UploadJobDetail>(`/api/v1/imports/jobs/${jobId}`, { signal });
    return { progress, job };
  }
  return { progress, job: null };
}

function uploadJobFailed(job: UploadJobDetail): boolean {
  return (job.status ?? '').toLowerCase() === 'failed' || (job.stage ?? '').toLowerCase() === 'failed';
}

/** A column layout not yet saved, or a saved one being re-mapped: the file headers the mapping step is working on. */
type NewLayoutDraft = {
  signature: string;
  /** Set when a saved layout is being re-mapped into the separate identifier columns. */
  layoutId?: number;
  filenames: string[];
  columns: string[];
  samples: Record<string, string[]>;
  /** Columns with no value in any of the layout's files, as far as they were read. */
  emptyColumns: string[];
  /** Fewest rows read from any of the layout's files; null when the server did not say. */
  rowsScanned: number | null;
  /** Every file of the layout was read to its end. */
  wholeFile: boolean;
  similar: { id: number; name: string } | null;
};

const LEGACY_PRODUCT_NOTE =
  'Older single product column. Re-map it to Part number, Barcode, Sales model or Customer product code.';

/** Notes under the file columns of a layout being mapped: empty columns, and the older product column. */
function columnNotesFor(l: NewLayoutDraft, draft: Record<string, string>): Record<string, string> | undefined {
  const notes: Record<string, string> = {};
  const empty = emptyColumnNote(l.rowsScanned, l.wholeFile, l.filenames.length);
  for (const c of l.emptyColumns) notes[c] = empty;
  if (l.layoutId != null) {
    for (const [h, t] of Object.entries(draft)) {
      if (t === LEGACY_PRODUCT_TARGET) notes[h] = notes[h] ? `${notes[h]} ${LEGACY_PRODUCT_NOTE}` : LEGACY_PRODUCT_NOTE;
    }
  }
  return Object.keys(notes).length ? notes : undefined;
}

/** The note under a column that showed no value in the rows read for the examples. */
export function emptyColumnNote(rowsScanned: number | null, wholeFile: boolean, fileCount = 1): string {
  const many = fileCount > 1;
  if (wholeFile) return many ? 'No values in these files.' : 'No values in this file.';
  if (rowsScanned == null) return 'No values found in the rows read.';
  return `No values found in the first ${rowsScanned.toLocaleString()} rows${many ? ' of each file' : ''}.`;
}

export type CstBulkUploadDialogProps = {
  open: boolean;
  onClose: () => void;
  /** First created batch job id — wizard continues with CST steward. */
  onJobsCreated: (jobIds: number[]) => void;
  /** The import mode picked in the wizard: apply loads matched rows as each file is read. */
  importMode?: 'validate' | 'apply';
  /** Reporting customer to start with (from a ?customer= link). */
  initialCustomerId?: number | null;
};

/** The older single product column; offered only while a layout still uses it. */
const LEGACY_PRODUCT_TARGET = 'raw_product_token';

/** A product identifier and a figure to load must be mapped (the same gate the server applies). */
const REQUIRED_GROUPS: CanonicalRequiredGroup[] = [
  {
    id: 'product',
    label: 'Product identifier (part number, barcode, sales model or customer product code)',
    anyOf: [
      'raw_part_number_token',
      'raw_barcode_token',
      'raw_sales_model_token',
      'raw_article_token',
      LEGACY_PRODUCT_TARGET,
    ],
  },
  {
    id: 'figure',
    label: 'Units sold or on-hand',
    anyOf: ['units_sold', 'reported_soh', 'total_sell_amount_ex_vat', 'total_sell_amount_inc_vat'],
  },
];

function extOk(name: string): boolean {
  const lower = name.toLowerCase();
  return ALLOWED_EXT.some((e) => lower.endsWith(e));
}

function stem(name: string): string {
  return name.replace(/\.[^.]+$/, '').trim() || name;
}

function missingGroups(draft: Record<string, string>): string[] {
  const mapped = new Set(Object.values(draft).filter(Boolean));
  return REQUIRED_GROUPS.filter((g) => !g.anyOf.some((t) => mapped.has(t))).map((g) => g.label);
}

function SavedLayouts({ customerId }: { customerId: number }) {
  const qc = useQueryClient();
  const [editing, setEditing] = useState<number | null>(null);
  const [name, setName] = useState('');
  const { data } = useQuery({
    queryKey: ['cst-layouts', customerId],
    queryFn: ({ signal }) => apiGet<SavedLayout[]>(`/api/v1/imports/cst/layouts?customer_id=${customerId}`, { signal }),
  });
  const patch = useMutation({
    mutationFn: ({ id, body }: { id: number; body: { name?: string; is_hidden?: boolean } }) =>
      apiPatch<SavedLayout>(`/api/v1/imports/cst/layouts/${id}`, body),
    onSuccess: () => {
      setEditing(null);
      void qc.invalidateQueries({ queryKey: ['cst-layouts', customerId] });
      void qc.invalidateQueries({ queryKey: ['cst-reporting-customers'] });
    },
  });
  if (!data) return null;
  return (
    <Stack spacing={0.5} data-testid="cst-saved-layouts">
      <Typography variant="caption" color="text.secondary">
        {data.length
          ? `Saved column layouts (${data.length}). A file whose headers match one is mapped automatically.`
          : 'No saved column layout yet. The first file you upload is mapped here and the layout is saved for this customer.'}
      </Typography>
      {data.map((l) =>
        editing === l.id ? (
          <Stack key={l.id} direction="row" spacing={1} alignItems="center">
            <TextField
              size="small"
              value={name}
              onChange={(e) => setName(e.target.value)}
              inputProps={{ 'aria-label': `Name of layout ${l.name}` }}
            />
            <Button
              size="small"
              disabled={!name.trim() || patch.isPending}
              onClick={() => patch.mutate({ id: l.id, body: { name: name.trim() } })}
            >
              Save name
            </Button>
            <Button size="small" onClick={() => setEditing(null)}>
              Cancel
            </Button>
          </Stack>
        ) : (
          <Stack key={l.id} direction="row" spacing={1} alignItems="center" data-testid={`cst-layout-${l.id}`}>
            <Chip size="small" variant="outlined" label={l.name} />
            <Typography variant="caption" color="text.secondary">
              {l.headers.length} columns{l.report_structure_type !== 'flat' ? ` · ${l.report_structure_type}` : ''}
            </Typography>
            <Button
              size="small"
              onClick={() => {
                setEditing(l.id);
                setName(l.name);
              }}
            >
              Rename
            </Button>
            <Button
              size="small"
              color="warning"
              disabled={patch.isPending}
              onClick={() => patch.mutate({ id: l.id, body: { is_hidden: true } })}
            >
              Remove
            </Button>
          </Stack>
        )
      )}
      {patch.isError ? <Alert severity="error">{safeDisplayError(patch.error)}</Alert> : null}
    </Stack>
  );
}

/**
 * Customer sell-through upload (N-0111, Warren 2026-10-16). The upload picks a reporting customer, not a
 * source. Each file is matched to one of that customer's saved column layouts by its headers; a file
 * whose headers match none opens the column-mapping step (the shared mapping panel) and the layout is
 * saved for the customer. All files then load into the one sell-through table with its standard columns:
 * files that share a report structure become one import job (per-file period, one steward pass).
 */
export function CstBulkUploadDialog({
  open,
  onClose,
  onJobsCreated,
  importMode = 'validate',
  initialCustomerId = null,
}: CstBulkUploadDialogProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [customerId, setCustomerId] = useState<number | ''>('');
  const [groupMode, setGroupMode] = useState(false);
  const [feedName, setFeedName] = useState('');
  const [sheet, setSheet] = useState('');
  const [headerRow, setHeaderRow] = useState('');
  const [customerColumn, setCustomerColumn] = useState('');
  const [allocations, setAllocations] = useState<Record<string, number>>({});
  const [groupDraft, setGroupDraft] = useState<Record<string, string>>({});
  const [reportWeek, setReportWeek] = useState('');
  // A "missing report" link from the Sell-through tab opens the upload for that customer.
  useEffect(() => {
    if (open && initialCustomerId != null) setCustomerId((c) => (c === '' ? initialCustomerId : c));
  }, [open, initialCustomerId]);
  const [files, setFiles] = useState<File[]>([]);
  const [preview, setPreview] = useState<BatchProposeResponse | null>(null);
  const [results, setResults] = useState<BatchJobsResponse | null>(null);
  const [options, setOptions] = useState<CstUploadOptions>(EMPTY_CST_UPLOAD_OPTIONS);
  /** Mapping drafts and names of the new layouts, keyed by layout signature. */
  const [drafts, setDrafts] = useState<Record<string, Record<string, string>>>({});
  const [layoutNames, setLayoutNames] = useState<Record<string, string>>({});
  /** Signatures of saved layouts the uploader chose to re-map into the separate identifier columns. */
  const [remapped, setRemapped] = useState<Record<string, boolean>>({});
  /** Jobs the upload created; the worker reads them after the upload returns. */
  const [processing, setProcessing] = useState<BatchJobResult[]>([]);
  const finishedRef = useRef(false);
  const qc = useQueryClient();

  const { data: customers, isLoading: customersLoading } = useQuery({
    queryKey: ['cst-upload-customers'],
    queryFn: ({ signal }) => apiGet<ReportingCustomer[]>('/api/v1/imports/cst/upload-customers', { signal }),
    enabled: open,
  });

  const polls = useQueries({
    queries: processing.map((r) => ({
      queryKey: ['cst-upload-job-progress', r.import_job_id],
      queryFn: ({ signal }: { signal?: AbortSignal }) => pollUploadJob(r.import_job_id as number, signal),
      enabled: open,
      refetchOnWindowFocus: false,
      refetchInterval: (q: { state: { data?: UploadJobPoll } }) => (q.state.data?.job ? false : UPLOAD_POLL_MS),
    })),
  });
  const processingDone = processing.length > 0 && polls.every((q) => q.data?.job != null);
  const processingBusy = processing.length > 0 && !processingDone;

  const resetPreview = useCallback(() => {
    setPreview(null);
    setResults(null);
    setDrafts({});
    setLayoutNames({});
    setRemapped({});
    setProcessing([]);
    setSheet('');
    setHeaderRow('');
    setCustomerColumn('');
    setAllocations({});
    setGroupDraft({});
    setReportWeek('');
  }, []);

  const addFiles = useCallback(
    (list: FileList | File[] | null) => {
      if (!list) return;
      const incoming = Array.from(list).filter((f) => extOk(f.name));
      // N-0111: pre-fill the year from the file names or their folder (never confirmed for the uploader).
      const suggested = suggestYearFromNames(incoming.flatMap((f) => [f.name, f.webkitRelativePath ?? '']));
      if (suggested != null) {
        setOptions((o) => (o.year === '' ? { ...o, year: String(suggested), yearConfirmed: false } : o));
      }
      setFiles((prev) => {
        const names = new Set(prev.map((f) => f.name.toLowerCase()));
        const next = [...prev];
        for (const f of incoming) {
          if (!names.has(f.name.toLowerCase())) {
            next.push(f);
            names.add(f.name.toLowerCase());
          }
        }
        return next;
      });
      resetPreview();
    },
    [resetPreview]
  );

  const removeAt = useCallback(
    (idx: number) => {
      setFiles((prev) => prev.filter((_, i) => i !== idx));
      resetPreview();
    },
    [resetPreview]
  );

  const canPropose = groupMode ? Boolean(feedName.trim()) && files.length === 1 : customerId !== '' && files.length > 0;
  const groupReport = preview?.group;
  const groupSheetReady = Boolean(groupReport?.columns && groupReport.sheet === sheet &&
    String(groupReport.header_row) === headerRow);
  const groupAllocationReady = groupSheetReady && Boolean(groupReport?.groups &&
    groupReport.customer_column === customerColumn);

  const propose = useMutation({
    mutationFn: async (): Promise<BatchProposeResponse> => {
      const fd = new FormData();
      if (groupMode) {
        fd.append('group', JSON.stringify({
          feed_name: feedName, sheet: sheet || undefined,
          header_row: headerRow ? Number(headerRow) : undefined,
          customer_column: customerColumn || undefined,
        }));
      } else {
        if (customerId === '') throw new Error('Pick the customer first');
        fd.append('customer_id', String(customerId));
      }
      for (const file of files) fd.append('files', file);
      return apiPostFormData<BatchProposeResponse>('/api/v1/imports/cst/batch-propose', fd);
    },
    onSuccess: (data) => {
      setPreview(data);
      setResults(null);
      if (data.group) {
        const report = data.group;
        if (report.header_row) setHeaderRow(String(report.header_row));
        setGroupDraft((draft) => report.customer_column ? draft : report.detected_mapping ?? {});
        setAllocations(Object.fromEntries(
          (report.groups ?? []).flatMap(({ token, customer_id }) =>
            customer_id == null ? [] : [[token, customer_id]]
          )
        ));
        return;
      }
      // Each distinct unmatched header set starts from what the parser detected (and the closest saved layout).
      const nextDrafts: Record<string, Record<string, string>> = {};
      const nextNames: Record<string, string> = {};
      for (const f of data.files ?? []) {
        if (!f.readable || f.layout || !f.layout_signature || nextDrafts[f.layout_signature]) continue;
        nextDrafts[f.layout_signature] = { ...f.detected_mapping };
        nextNames[f.layout_signature] = `${stem(f.filename)} layout`;
      }
      setDrafts(nextDrafts);
      setLayoutNames(nextNames);
    },
  });

  const newLayouts = useMemo<NewLayoutDraft[]>(() => {
    const bySig = new Map<string, NewLayoutDraft>();
    for (const f of preview?.files ?? []) {
      if (!f.readable || !f.layout_signature) continue;
      if (f.layout && !remapped[f.layout_signature]) continue;
      const empty = f.empty_sample_columns ?? f.columns.filter((c) => !f.samples[c]?.length);
      const rows = f.sample_rows_scanned ?? null;
      const cur = bySig.get(f.layout_signature);
      if (cur) {
        cur.filenames.push(f.filename);
        // A column empty in the first file takes its examples from the next file that has some.
        for (const c of cur.columns) {
          if (!cur.samples[c]?.length && f.samples[c]?.length) cur.samples = { ...cur.samples, [c]: f.samples[c] };
        }
        cur.emptyColumns = cur.emptyColumns.filter((c) => empty.includes(c));
        cur.rowsScanned = cur.rowsScanned == null || rows == null ? null : Math.min(cur.rowsScanned, rows);
        cur.wholeFile = cur.wholeFile && f.samples_whole_file === true;
      } else
        bySig.set(f.layout_signature, {
          signature: f.layout_signature,
          layoutId: f.layout?.id,
          filenames: [f.filename],
          columns: f.columns,
          samples: f.samples,
          emptyColumns: empty,
          rowsScanned: rows,
          wholeFile: f.samples_whole_file === true,
          similar: f.similar_layout ?? null,
        });
    }
    return [...bySig.values()];
  }, [preview, remapped]);

  /**
   * Saved layouts the files matched. Every one can be edited (its columns re-mapped); the ones that still
   * map the older single product column load as before and are offered a re-map into the separate slots.
   */
  const legacyLayouts = useMemo(() => {
    const bySig = new Map<
      string,
      { signature: string; name: string; mapping: Record<string, string>; filenames: string[]; legacy: boolean }
    >();
    for (const f of preview?.files ?? []) {
      if (!f.readable || !f.layout || !f.layout_signature) continue;
      const cur = bySig.get(f.layout_signature);
      if (cur) cur.filenames.push(f.filename);
      else
        bySig.set(f.layout_signature, {
          signature: f.layout_signature,
          name: f.layout.name,
          mapping: f.layout.mapping ?? {},
          filenames: [f.filename],
          legacy: !!f.layout.legacy_product_slot,
        });
    }
    return [...bySig.values()];
  }, [preview]);

  const mappingGaps = useMemo(
    () => newLayouts.flatMap((l) => missingGroups(drafts[l.signature] ?? {})),
    [newLayouts, drafts]
  );
  const readableCount = (preview?.files ?? []).filter((f) => f.readable).length;
  const hasGroupPeriodColumn = Object.values(groupDraft).includes('raw_period_ref');
  const validReportWeek = new Date(reportWeek).getUTCDay() === 1;
  const canUpload = canPropose && (groupMode
    ? groupAllocationReady && Object.keys(allocations).length > 0 && missingGroups(groupDraft).length === 0
      && (hasGroupPeriodColumn || validReportWeek)
    : preview != null && readableCount > 0 && mappingGaps.length === 0);
  const heldRows = (groupReport?.groups ?? []).reduce(
    (total, row) => total + (allocations[row.token] == null ? row.rows : 0), 0
  );

  const upload = useMutation({
    mutationFn: async (): Promise<BatchJobsResponse> => {
      const fd = new FormData();
      for (const file of files) fd.append('files', file);
      if (groupMode) {
        fd.append('group', JSON.stringify({
          feed_name: feedName, sheet, header_row: Number(headerRow), customer_column: customerColumn,
          digest: groupReport?.digest, allocations, field_mapping: groupDraft,
          ...(hasGroupPeriodColumn ? {} : { report_week: reportWeek }),
        }));
      } else {
        if (customerId === '') throw new Error('Pick the customer first');
        fd.append('customer_id', String(customerId));
      }
      if (!groupMode && newLayouts.length) {
        fd.append(
          'layouts',
          JSON.stringify(
            newLayouts.map((l) => ({
              signature: l.signature,
              ...(l.layoutId != null ? { layout_id: l.layoutId } : {}),
              name: (layoutNames[l.signature] ?? '').trim(),
              field_mapping: drafts[l.signature] ?? {},
            }))
          )
        );
      }
      appendCstUploadOptions(fd, options);
      fd.append('import_mode', importMode);
      return apiPostFormData<BatchJobsResponse>('/api/v1/imports/cst/batch-jobs', fd);
    },
    onSuccess: (data) => {
      setResults(data);
      // The upload returns once the files are stored; the worker reads them. Follow each job below.
      finishedRef.current = false;
      setProcessing(data.jobs.filter((j) => j.outcome === 'created' && j.import_job_id != null));
    },
  });
  const busy = upload.isPending || processingBusy;

  const closeDialog = useCallback(() => {
    // Closing while the worker reads the files leaves the load running; it shows under Import jobs.
    if (processing.length) void qc.invalidateQueries({ queryKey: ['import-jobs'] });
    setProcessing([]);
    onClose();
  }, [processing.length, qc, onClose]);

  // When every job is read (as the inline upload used to return), carry on exactly as before.
  useEffect(() => {
    if (!processingDone || finishedRef.current) return;
    finishedRef.current = true;
    const ids = processing.map((r) => r.import_job_id as number);
    onJobsCreated(ids);
    const jobFailed = polls.some((q) => q.data?.job != null && uploadJobFailed(q.data.job));
    // Stay open when a file could not be placed or a load failed, so the reason stays on screen.
    if (!groupMode && !jobFailed && !(results?.jobs ?? []).some((j) => j.outcome === 'error')) closeDialog();
  }, [processingDone, processing, polls, results, onJobsCreated, closeDialog, groupMode]);

  const targets = preview?.targets ?? [];
  /** The older single product column is offered for a layout only while that layout still maps it. */
  const targetsFor = (draft: Record<string, string>): CanonicalTargetOption[] =>
    Object.values(draft).includes(LEGACY_PRODUCT_TARGET)
      ? targets
      : targets.filter((t) => t.value !== LEGACY_PRODUCT_TARGET);
  const failed = (results?.jobs ?? []).filter((r) => r.outcome === 'error');

  return (
    <Dialog open={open} onClose={closeDialog} fullWidth maxWidth="md" data-testid="cst-bulk-upload-dialog">
      <DialogTitle>Upload customer sell-through</DialogTitle>
      <DialogContent>
        <Stack spacing={2} sx={{ mt: 1 }}>
          <TextField
            select size="small" label="Assign customers" value={groupMode ? 'file' : 'single'}
            disabled={busy || propose.isPending}
            onChange={(event) => {
              setGroupMode(event.target.value === 'file');
              resetPreview();
            }}
          >
            <MenuItem value="single">One customer</MenuItem>
            <MenuItem value="file">Customers from file</MenuItem>
          </TextField>
          {groupMode ? (
            <TextField
              size="small" label="Report feed name" value={feedName}
              disabled={busy || propose.isPending} inputProps={{ maxLength: 200 }}
              helperText="Use the same name next time to reuse the approved customer mappings."
              onChange={(e) => {
                setFeedName(e.target.value);
                resetPreview();
              }}
            />
          ) : (
            <Autocomplete
              openOnFocus
              size="small"
              options={customers ?? []}
              filterOptions={filterCustomers}
              getOptionLabel={(option) => option.name}
              getOptionKey={(option) => option.id}
              isOptionEqualToValue={(option, value) => option.id === value.id}
              value={customers?.find((customer) => customer.id === customerId) ?? null}
              loading={customersLoading}
              disabled={busy || propose.isPending}
              onChange={(_, value) => {
                setCustomerId(value?.id ?? '');
                resetPreview();
              }}
              renderInput={(params) => <TextField {...params} label="Customer" />}
              data-testid="cst-customer-select"
            />
          )}
          {!groupMode && !customersLoading && customers && customers.length === 0 ? (
            <Alert severity="warning">No active customers are available in Customer Master.</Alert>
          ) : null}
          {groupMode || customerId === '' ? null : <SavedLayouts customerId={customerId} />}

          <CstUploadOptionsFields
            value={options}
            onChange={setOptions}
            disabled={busy}
            testIdPrefix="cst-bulk"
          />

          <Box
            onDragOver={(e) => e.preventDefault()}
            onDrop={(e) => {
              e.preventDefault();
              if (!busy && !propose.isPending) addFiles(e.dataTransfer.files);
            }}
            sx={{ border: '1px dashed', borderColor: 'divider', borderRadius: 1, p: 2, textAlign: 'center' }}
            data-testid="cst-bulk-dropzone"
          >
            <CloudUploadOutlinedIcon color="action" sx={{ mb: 1 }} />
            <Typography variant="body2" gutterBottom>
              Drop CSV / XLSX files here, or choose files
            </Typography>
            <Button
              size="small"
              variant="outlined"
              onClick={() => inputRef.current?.click()}
              disabled={propose.isPending || busy}
            >
              Choose files
            </Button>
            <input
              ref={inputRef}
              type="file"
              multiple
              accept={ACCEPT}
              hidden
              onChange={(e) => {
                addFiles(e.target.files);
                e.target.value = '';
              }}
            />
          </Box>
          {files.length ? (
            <Table size="small" data-testid="cst-bulk-file-list">
              <TableHead>
                <TableRow>
                  <TableCell>File</TableCell>
                  <TableCell>Column layout</TableCell>
                  <TableCell width={80} />
                </TableRow>
              </TableHead>
              <TableBody>
                {files.map((f, i) => {
                  // By position, never by name: two files may share a name.
                  const info = preview?.files?.find((x) => x.index === i) ?? preview?.files?.[i];
                  return (
                    <TableRow key={`${f.name}-${i}`}>
                      <TableCell>{f.name}</TableCell>
                      <TableCell>
                        {!info ? (
                          '—'
                        ) : !info.readable ? (
                          <Chip size="small" color="error" variant="outlined" label="Cannot read this file" />
                        ) : info.layout ? (
                          <Chip
                            size="small"
                            color={info.layout.legacy_product_slot ? 'default' : 'success'}
                            variant="outlined"
                            label={`Layout: ${info.layout.name}${info.layout.legacy_product_slot ? ' (older product column)' : ''}`}
                          />
                        ) : (
                          <Chip size="small" color="warning" variant="outlined" label="New layout: map the columns" />
                        )}
                      </TableCell>
                      <TableCell align="right">
                        <IconButton
                          size="small"
                          aria-label={`remove ${f.name}`}
                          onClick={() => removeAt(i)}
                          disabled={propose.isPending || busy}
                        >
                          <DeleteOutlineIcon fontSize="small" />
                        </IconButton>
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          ) : null}
          {groupMode && files.length > 1 ? <Alert severity="warning">Choose one group report.</Alert> : null}
          {groupMode && groupReport?.sheets ? (
            <Stack spacing={1}>
              <TextField
                select size="small" label="Detail worksheet" value={sheet} disabled={busy || propose.isPending}
                onChange={(e) => {
                  setSheet(e.target.value);
                  setHeaderRow('');
                  setCustomerColumn('');
                }}
              >
                {groupReport.sheets.map((name) => <MenuItem key={name} value={name}>{name}</MenuItem>)}
              </TextField>
              {sheet ? (
                <TextField
                  size="small" label="Header row" type="number" value={headerRow} disabled={busy || propose.isPending}
                  inputProps={{ min: 1 }} onChange={(e) => {
                    setHeaderRow(e.target.value);
                    setCustomerColumn('');
                  }}
                />
              ) : null}
              {groupSheetReady ? (
                <TextField
                  select size="small" label="Customer column" value={customerColumn} disabled={busy || propose.isPending}
                  onChange={(e) => setCustomerColumn(e.target.value)}
                >
                  {groupReport.columns?.map((col) => <MenuItem key={col} value={col}>{col}</MenuItem>)}
                </TextField>
              ) : null}
            </Stack>
          ) : null}
          {canPropose && (groupMode || !preview) ? (
            <Button
              variant="outlined"
              onClick={() => void propose.mutateAsync()}
              disabled={propose.isPending || busy}
              data-testid="cst-bulk-preview-groups"
            >
              {groupMode
                ? customerColumn ? 'Preview customer allocation' : sheet ? 'Check worksheet' : 'Check workbook'
                : 'Check column layouts'}
            </Button>
          ) : null}
          {propose.isPending ? <LinearProgress /> : null}
          {propose.isError ? <Alert severity="error">{safeDisplayError(propose.error)}</Alert> : null}

          {groupMode && groupAllocationReady && groupReport?.groups ? (
            <Stack spacing={1} data-testid="cst-group-allocation">
              <Table size="small" aria-label="Customer allocation">
                <TableHead><TableRow><TableCell>Customer in file</TableCell><TableCell>Rows</TableCell><TableCell>Customer Master</TableCell></TableRow></TableHead>
                <TableBody>
                  {groupReport.groups.map((row) => (
                    <TableRow key={row.token}>
                      <TableCell>{row.name || 'Blank'}</TableCell>
                      <TableCell>{row.rows.toLocaleString()}</TableCell>
                      <TableCell>
                        <Autocomplete
                          size="small"
                          options={customers ?? []}
                          filterOptions={filterCustomers}
                          getOptionLabel={(option) => option.name}
                          getOptionKey={(option) => option.id}
                          isOptionEqualToValue={(option, value) => option.id === value.id}
                          value={customers?.find((customer) => customer.id === allocations[row.token]) ?? null}
                          disabled={!row.token || busy || propose.isPending}
                          onChange={(_, customer) => setAllocations((previous) => {
                            const next = { ...previous };
                            if (customer) next[row.token] = customer.id;
                            else delete next[row.token];
                            return next;
                          })}
                          renderInput={(params) => (
                            <TextField {...params} label={`Customer for ${row.name || 'blank rows'}`} placeholder="Keep held" />
                          )}
                        />
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
              <Typography variant="body2" color="text.secondary">
                Uploading saves your customer mappings for this report feed.
              </Typography>
              {heldRows > 0 ? <Alert severity="info">{heldRows.toLocaleString()} rows have no allocation and will stay out of sell-through.</Alert> : null}
              <CanonicalColumnMappingPanel
                testIdPrefix="cst-group-map"
                fileHeaders={(groupReport.columns ?? []).filter((col) => col !== customerColumn)}
                draft={groupDraft}
                onChange={setGroupDraft}
                columnSamples={groupReport.samples}
                targetOptions={targetsFor(groupDraft)}
                requiredGroups={REQUIRED_GROUPS}
                disabled={busy || propose.isPending}
              />
              {!hasGroupPeriodColumn ? (
                <TextField
                  type="date"
                  size="small"
                  label="Report week starting"
                  value={reportWeek}
                  onChange={(event) => setReportWeek(event.target.value)}
                  slotProps={{ inputLabel: { shrink: true } }}
                  error={reportWeek !== '' && !validReportWeek}
                  helperText="Choose the Monday for a weekly file without a Period column."
                />
              ) : null}
            </Stack>
          ) : null}
          {preview && !groupMode ? (
            <Stack spacing={2} data-testid="cst-bulk-group-preview">
              {(preview.files ?? [])
                .filter((f) => !f.readable)
                .map((f, i) => (
                  <Alert key={`${f.index ?? i}-${f.filename}`} severity="error">
                    {f.filename}: {f.unreadable_reason ?? 'could not be read'}. It will be skipped.
                  </Alert>
                ))}
              {newLayouts.length === 0 && readableCount > 0 ? (
                <Alert severity="success">
                  Every file matches a saved layout of this customer. Nothing to map.
                </Alert>
              ) : null}
              {legacyLayouts
                .filter((l) => !remapped[l.signature])
                .map((l) => (
                  <Alert
                    key={l.signature}
                    severity="info"
                    data-testid={l.legacy ? `cst-legacy-layout-${l.signature}` : `cst-saved-layout-${l.signature}`}
                    action={
                      <Button
                        size="small"
                        data-testid={`cst-remap-${l.signature}`}
                        onClick={() => {
                          setRemapped((p) => ({ ...p, [l.signature]: true }));
                          // Start from what the layout maps today; its older product column is left to re-map.
                          setDrafts((p) => ({ ...p, [l.signature]: { ...l.mapping } }));
                          setLayoutNames((p) => ({ ...p, [l.signature]: l.name }));
                        }}
                      >
                        {l.legacy ? 'Re-map product columns' : 'Edit column mapping'}
                      </Button>
                    }
                  >
                    {l.legacy
                      ? `Layout ${l.name} maps one product column that may hold any identifier. It keeps loading as before. You can re-map it into Part number, Barcode, Sales model and Customer product code.`
                      : `Layout ${l.name} is saved for this customer. Change how its columns are mapped, and the layout is updated.`}
                  </Alert>
                ))}
              {newLayouts.map((l) => {
                const gaps = missingGroups(drafts[l.signature] ?? {});
                return (
                  <Box
                    key={l.signature}
                    sx={{ border: 1, borderColor: gaps.length ? 'warning.main' : 'divider', borderRadius: 1, p: 1.5 }}
                    data-testid={`cst-new-layout-${l.signature}`}
                  >
                    <Stack spacing={1}>
                      <Typography variant="subtitle2">
                        {l.layoutId != null ? 'Re-map column layout' : 'New column layout'} · {l.filenames.length} file
                        {l.filenames.length === 1 ? '' : 's'}
                      </Typography>
                      <Stack direction="row" flexWrap="wrap" gap={0.5}>
                        {l.filenames.map((n, i) => (
                          <Chip key={`${i}-${n}`} size="small" variant="outlined" label={n} />
                        ))}
                      </Stack>
                      {l.similar ? (
                        <Typography variant="caption" color="text.secondary">
                          Started from the closest saved layout, {l.similar.name}. Check each column.
                        </Typography>
                      ) : null}
                      <TextField
                        size="small"
                        label="Layout name"
                        value={layoutNames[l.signature] ?? ''}
                        onChange={(e) => setLayoutNames((p) => ({ ...p, [l.signature]: e.target.value }))}
                        disabled={l.layoutId != null}
                        sx={{ maxWidth: 420 }}
                      />
                      <CanonicalColumnMappingPanel
                        testIdPrefix={`cst-map-${l.signature}`}
                        fileHeaders={l.columns}
                        draft={drafts[l.signature] ?? {}}
                        onChange={(next) => setDrafts((p) => ({ ...p, [l.signature]: next }))}
                        targetOptions={targetsFor(drafts[l.signature] ?? {})}
                        columnNotes={columnNotesFor(l, drafts[l.signature] ?? {})}
                        columnSamples={l.samples}
                        requiredGroups={REQUIRED_GROUPS}
                        disabled={busy}
                      />
                    </Stack>
                  </Box>
                );
              })}
            </Stack>
          ) : null}

          {upload.isPending ? <LinearProgress /> : null}
          {upload.isError ? <Alert severity="error">{safeDisplayError(upload.error)}</Alert> : null}
          {failed.map((r, i) => (
            <Alert severity="error" key={i} data-testid="cst-bulk-error">
              {r.filenames.join(', ')}: {r.error}
            </Alert>
          ))}
          {processing.length ? (
            <Stack spacing={1} data-testid="cst-bulk-processing">
              {processing.map((r, i) => {
                const poll = polls[i]?.data;
                const job = poll?.job;
                const label = r.filenames.join(', ');
                if (job && uploadJobFailed(job)) {
                  return (
                    <Alert severity="error" key={r.import_job_id} data-testid="cst-bulk-job-failed">
                      {label}: {job.error_summary || 'The load failed.'}
                    </Alert>
                  );
                }
                if (job) {
                  return (
                    <Alert severity="success" key={r.import_job_id} data-testid="cst-bulk-job-done">
                      {groupMode ? <Link href={`/admin/imports?job=${job.id}`}>{label}</Link> : label}
                      {': '}{job.stage === 'loaded' ? 'loaded' : 'read and checked'}
                      {job.status === 'completed_with_errors' && job.error_summary ? ` (${job.error_summary})` : ''}
                    </Alert>
                  );
                }
                const progress = poll?.progress;
                const pct = Number(progress?.pct ?? 0);
                const total = Number(progress?.total_rows ?? 0);
                return (
                  <Box key={r.import_job_id} data-testid="cst-bulk-job-progress">
                    <Typography variant="body2">
                      {label}: {progress?.phase_label || 'Queued'}
                      {total ? ` · ${Number(progress?.current_row ?? 0).toLocaleString()} of ${total.toLocaleString()} rows` : ''}
                    </Typography>
                    <LinearProgress
                      variant={pct > 0 ? 'determinate' : 'indeterminate'}
                      value={pct > 0 ? Math.min(100, pct) : undefined}
                      aria-label={`Reading ${label}`}
                    />
                  </Box>
                );
              })}
              {polls.find((q) => q.error)?.error ? (
                <Alert severity="warning">
                  Could not read the progress: {safeDisplayError(polls.find((q) => q.error)?.error)}. Trying again.
                </Alert>
              ) : null}
              {processingBusy ? (
                <Typography variant="caption" color="text.secondary">
                  The files are stored and being read in the background. You can close this window; the load carries
                  on and shows under Import jobs.
                </Typography>
              ) : null}
            </Stack>
          ) : null}
        </Stack>
      </DialogContent>
      <DialogActions>
        <Button onClick={closeDialog} disabled={upload.isPending}>
          Close
        </Button>
        <Button
          variant="contained"
          disabled={!canUpload || busy || propose.isPending || (groupMode && processingDone)}
          onClick={() => void upload.mutateAsync()}
          startIcon={busy ? <CircularProgress size={16} /> : undefined}
          data-testid="cst-bulk-upload-submit"
        >
          Upload files
        </Button>
      </DialogActions>
    </Dialog>
  );
}
