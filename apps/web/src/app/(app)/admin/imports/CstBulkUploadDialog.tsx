'use client';

import CloudUploadOutlinedIcon from '@mui/icons-material/CloudUploadOutlined';
import DeleteOutlineIcon from '@mui/icons-material/DeleteOutline';
import {
  Alert,
  Autocomplete,
  Box,
  Button,
  Chip,
  Checkbox,
  FormControlLabel,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  IconButton,
  LinearProgress,
  MenuItem,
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
import { apiGet, apiPatch, apiPost, apiPostFormData, safeDisplayError } from '@/lib/api';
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

type Feed = { id: number; name: string; fixed_customer_id: number | null; shared_article_numbers: boolean };

export type SavedLayout = {
  id: number;
  source_id: number;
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
  onValidated?: (jobId: number) => void;
  /** Reporting customer to start with (from a ?customer= link). */
  initialCustomerId?: number | null;
  retryFileName?: string;
  initialFeedName?: string;
};

/** The older single product column; offered only while a layout still uses it. */
const LEGACY_PRODUCT_TARGET = 'raw_product_token';

/** A product identifier and a figure to load must be mapped (the same gate the server applies). */
export const CST_REQUIRED_COLUMN_GROUPS: CanonicalRequiredGroup[] = [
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

function missingGroups(draft: Record<string, string>, requiredGroups: CanonicalRequiredGroup[]): string[] {
  const mapped = new Set(Object.values(draft).filter(Boolean));
  return requiredGroups.filter((g) => !g.anyOf.some((t) => mapped.has(t))).map((g) => g.label);
}

function SavedLayouts({ feedId }: { feedId: number }) {
  const qc = useQueryClient();
  const [editing, setEditing] = useState<number | null>(null);
  const [name, setName] = useState('');
  const { data } = useQuery({
    queryKey: ['cst-layouts', feedId],
    queryFn: ({ signal }) => apiGet<SavedLayout[]>(`/api/v1/imports/cst/layouts?source_id=${feedId}`, { signal }),
  });
  const patch = useMutation({
    mutationFn: ({ id, body }: { id: number; body: { name?: string; is_hidden?: boolean } }) =>
      apiPatch<SavedLayout>(`/api/v1/imports/cst/layouts/${id}`, body),
    onSuccess: () => {
      setEditing(null);
      void qc.invalidateQueries({ queryKey: ['cst-layouts', feedId] });
      void qc.invalidateQueries({ queryKey: ['cst-feeds'] });
    },
  });
  if (!data) return null;
  return (
    <Stack spacing={0.5} data-testid="cst-saved-layouts">
      <Typography variant="caption" color="text.secondary">
        {data.length
          ? `Saved column layouts (${data.length}). A file whose headers match one is mapped automatically.`
          : 'No saved column layout yet. The first file you upload is mapped here and the layout is saved for this feed.'}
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

export function CstBulkUploadDialog({
  open, onClose, onJobsCreated, onValidated, initialCustomerId = null, initialFeedName = '', retryFileName,
}: CstBulkUploadDialogProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [feed, setFeed] = useState<Feed | null>(null);
  const [feedInput, setFeedInput] = useState(initialFeedName);
  const [fixedCustomer, setFixedCustomer] = useState<ReportingCustomer | null>(null);
  const [shareArticles, setShareArticles] = useState(false);
  const [sheets, setSheets] = useState<Record<string, string>>({});
  const [week, setWeek] = useState('');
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

  const feeds = useQuery({
    queryKey: ['cst-feeds'],
    queryFn: ({ signal }) => apiGet<{ feeds: Feed[] }>('/api/v1/imports/cst/feeds', { signal }),
    enabled: open,
  });
  // D5: create only when no feed has this exact name (spacing and case ignored). Feeds whose names
  // merely contain the text stay in the list to pick from.
  const normalizeFeedName = (value: string) => value.trim().split(/\s+/).join(' ').toLowerCase();
  const normalizedName = normalizeFeedName(feedInput);
  const canCreate = !feed && normalizedName.length > 0 && feeds.isSuccess &&
    !feeds.data.feeds.some((f) => normalizeFeedName(f.name) === normalizedName);
  const customers = useQuery({
    queryKey: ['cst-upload-customers'],
    queryFn: ({ signal }) => apiGet<ReportingCustomer[]>('/api/v1/imports/cst/upload-customers', { signal }),
    enabled: open && canCreate,
  });
  const initialFeedApplied = useRef(false);
  useEffect(() => {
    if (initialFeedApplied.current || !feeds.isSuccess) return;
    initialFeedApplied.current = true;
    const match = feeds.data?.feeds.find((f) =>
      (initialFeedName && f.name.toLowerCase() === initialFeedName.toLowerCase()) ||
      (initialCustomerId != null && f.fixed_customer_id === initialCustomerId));
    if (match) { setFeed(match); setFeedInput(match.name); }
  }, [feeds.data, feeds.isSuccess, initialFeedName, initialCustomerId]);
  function selectSavedFeed(saved: Feed) {
    qc.setQueryData<{feeds: Feed[]}>(['cst-feeds'], (old) => ({
      feeds: [...(old?.feeds ?? []).filter((f) => f.id !== saved.id), saved],
    }));
    setFeed(saved);
    setFeedInput(saved.name);
  }
  const createFeed = useMutation({
    mutationFn: () => apiPost<Feed>('/api/v1/imports/cst/feeds', {
      name: feedInput.trim(), fixed_customer_id: fixedCustomer?.id ?? null,
      shared_article_numbers: !fixedCustomer && shareArticles,
    }),
    onSuccess: selectSavedFeed,
  });
  const updateFeed = useMutation({
    mutationFn: ({id, enabled}: {id: number; enabled: boolean}) =>
      apiPatch<Feed>(`/api/v1/imports/cst/feeds/${id}`, { shared_article_numbers: enabled }),
    onSuccess: selectSavedFeed,
  });
  const sheetQueries = useQueries({ queries: files.map((file) => ({
    queryKey: ['cst-worksheet-list', file.name, file.size, file.lastModified],
    queryFn: async () => {
      const fd = new FormData();
      fd.append('files', file);
      return apiPostFormData<{ sheets: string[] }>('/api/v1/imports/cst/worksheets', fd);
    },
    enabled: open && !file.name.toLowerCase().endsWith('.csv'),
    gcTime: 0,
    staleTime: Infinity,
  })) });
  const sheetFor = (file: File, index: number) => {
    if (file.name.toLowerCase().endsWith('.csv')) return 'Sheet1';
    const available = sheetQueries[index]?.data?.sheets ?? [];
    return available.includes(sheets[file.name]) ? sheets[file.name] : available.length === 1 ? available[0] : '';
  };
  const requiredGroups = useMemo(() => feed && feed.fixed_customer_id == null
    ? [...CST_REQUIRED_COLUMN_GROUPS, { id: 'customer', label: 'Customer', anyOf: ['raw_customer_token'] }]
    : CST_REQUIRED_COLUMN_GROUPS, [feed]);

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

  const canPropose = feed != null && files.length > 0 && files.every((file, i) => sheetFor(file, i));
  function fileForm(file: File, index: number) {
    if (!feed || !sheetFor(file, index)) throw new Error('Choose a feed and worksheet first');
    const fd = new FormData();
    fd.append('source_id', String(feed.id));
    fd.append('sheet', sheetFor(file, index));
    fd.append('files', file);
    return fd;
  }
  const propose = useMutation({
    mutationFn: async (): Promise<BatchProposeResponse> => {
      const results = await Promise.all(files.map((file, index) => apiPostFormData<BatchProposeResponse>(
        '/api/v1/imports/cst/batch-propose', fileForm(file, index))));
      return { group_count: results.length, file_count: files.length, targets: results[0]?.targets,
        files: results.flatMap((result, index) => (result.files ?? []).map((f) => ({ ...f, index }))) };
    },
    onSuccess: (data) => {
      setPreview(data);
      setResults(null);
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
    () => newLayouts.flatMap((l) => missingGroups(drafts[l.signature] ?? {}, requiredGroups)),
    [newLayouts, drafts, requiredGroups]
  );
  const readableCount = (preview?.files ?? []).filter((f) => f.readable).length;
  const requiresWeek = (f: FileLayoutInfo) => feed?.fixed_customer_id == null && f.readable &&
    !Object.values(drafts[f.layout_signature ?? ''] ?? f.layout?.mapping ?? {}).includes('raw_period_ref');
  const needsWeek = preview?.files?.some(requiresWeek);
  const validWeek = !needsWeek || (week && new Date(week).getUTCDay() === 1);
  const canUpload = canPropose && preview != null && readableCount > 0 && mappingGaps.length === 0 && validWeek;
  const upload = useMutation({
    mutationFn: async (): Promise<BatchJobsResponse> => {
      const jobs: BatchJobResult[] = [];
      for (const [index, file] of files.entries()) {
        const info = preview?.files?.[index];
        if (!info?.readable) continue;
        const fd = fileForm(file, index);
        const layout = newLayouts.find((l) => l.signature === info.layout_signature);
        if (layout) fd.append('layouts', JSON.stringify([{
          signature: layout.signature, layout_id: layout.layoutId,
          name: (layoutNames[layout.signature] ?? '').trim(), field_mapping: drafts[layout.signature] ?? {},
        }]));
        if (requiresWeek(info)) fd.append('report_week', week);
        appendCstUploadOptions(fd, options);
        fd.append('import_mode', 'validate');
        try {
          const result = await apiPostFormData<BatchJobsResponse>('/api/v1/imports/cst/batch-jobs', fd);
          jobs.push(...result.jobs);
        } catch (error) {
          jobs.push({outcome: 'error', filenames: [file.name], error: safeDisplayError(error)});
        }
      }
      return {jobs, group_count: jobs.length};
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
    if (!jobFailed && !(results?.jobs ?? []).some((j) => j.outcome === 'error')) {
      closeDialog();
      if (ids.length) onValidated?.(ids[0]);
    }
  }, [processingDone, processing, polls, results, onJobsCreated, onValidated, closeDialog]);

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
          {retryFileName && <Alert severity="info">Choose {retryFileName} to validate it in a new job.</Alert>}
          <Autocomplete
            openOnFocus size="small" options={feeds.data?.feeds ?? []}
            value={feed} inputValue={feedInput} loading={feeds.isLoading}
            getOptionLabel={(f) => f.name} getOptionKey={(f) => f.id}
            isOptionEqualToValue={(a, b) => a.id === b.id} clearOnBlur={false}
            disabled={busy || propose.isPending || createFeed.isPending || updateFeed.isPending}
            onInputChange={(_, text, reason) => {
              if (reason !== 'reset') {
                setFeedInput(text);
                if (feed && text !== feed.name) { setFeed(null); resetPreview(); }
              }
            }}
            onChange={(_, value) => { setFeed(value); setFeedInput(value?.name ?? ''); resetPreview(); }}
            renderInput={(params) => <TextField {...params} label="Report feed" />}
            noOptionsText="No matching feed" data-testid="cst-feed-select"
          />
          {feeds.isError && <Alert severity="error">{safeDisplayError(feeds.error)}</Alert>}
          {canCreate && <Stack spacing={1}>
            <Autocomplete size="small" options={customers.data ?? []} value={fixedCustomer}
              getOptionLabel={(c) => c.name} getOptionKey={(c) => c.id}
              onChange={(_, value) => setFixedCustomer(value)}
              renderInput={(params) => <TextField {...params} label="Fixed customer (optional)"
                helperText="Leave empty to map customers from a file column." />} />
            {customers.isError && <Alert severity="error">{safeDisplayError(customers.error)}</Alert>}
            {!fixedCustomer && <FormControlLabel control={<Checkbox checked={shareArticles}
              onChange={(e) => setShareArticles(e.target.checked)} />}
              label="Article numbers shared across this feed's customers" />}
            <Button disabled={createFeed.isPending} onClick={() => createFeed.mutate()}>Create feed &ldquo;{feedInput.trim()}&rdquo;</Button>
            {createFeed.isError && <Alert severity="error">{safeDisplayError(createFeed.error)}</Alert>}
          </Stack>}
          {feed && feed.fixed_customer_id == null && (
            <FormControlLabel control={<Checkbox checked={feed.shared_article_numbers}
              disabled={busy || propose.isPending || updateFeed.isPending}
              onChange={(e) => updateFeed.mutate({ id: feed.id, enabled: e.target.checked })} />}
              label="Article numbers shared across this feed's customers" />
          )}
          {updateFeed.isError && <Alert severity="error">{safeDisplayError(updateFeed.error)}</Alert>}
          {feed && <SavedLayouts feedId={feed.id} />}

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
              if (feed && !busy && !propose.isPending) addFiles(e.dataTransfer.files);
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
              disabled={!feed || propose.isPending || busy}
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
                      <TableCell>
                        {f.name}
                        {!f.name.toLowerCase().endsWith('.csv') && (
                          <Stack spacing={1} sx={{ mt: 1 }}>
                            {sheetQueries[i]?.isError ? <Alert severity="error">{safeDisplayError(sheetQueries[i]?.error)}</Alert> :
                            <TextField size="small" select label="Worksheet" value={sheetFor(f, i)}
                              disabled={busy || propose.isPending || !sheetQueries[i]?.data}
                              onChange={(e) => { setSheets((old) => ({ ...old, [f.name]: e.target.value })); resetPreview(); }}>
                              {(sheetQueries[i]?.data?.sheets ?? []).map((sheet) =>
                                <MenuItem key={sheet} value={sheet}>{sheet}</MenuItem>)}
                            </TextField>}
                          </Stack>)}
                      </TableCell>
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
                          disabled={!feed || propose.isPending || busy}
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
          {canPropose && !preview ? (
            <Button
              variant="outlined"
              onClick={() => propose.mutate()}
              disabled={!feed || propose.isPending || busy}
              data-testid="cst-bulk-preview-groups"
            >
              Check column layouts
            </Button>
          ) : null}
          {propose.isPending ? <LinearProgress /> : null}
          {propose.isError ? <Alert severity="error">{safeDisplayError(propose.error)}</Alert> : null}

          {preview ? (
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
                  Every file matches a saved layout of this feed. Nothing to map.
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
                      : `Layout ${l.name} is saved for this feed. Change how its columns are mapped, and the layout is updated.`}
                  </Alert>
                ))}
              {newLayouts.map((l) => {
                const gaps = missingGroups(drafts[l.signature] ?? {}, requiredGroups);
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
                        requiredGroups={requiredGroups}
                        disabled={busy}
                      />
                    </Stack>
                  </Box>
                );
              })}
            </Stack>
          ) : null}

          {needsWeek && <TextField size="small" type="date" label="Report week starting"
            value={week} onChange={(e) => setWeek(e.target.value)} InputLabelProps={{ shrink: true }}
            helperText="Choose the Monday of the report week." />}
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
                      {label}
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
          disabled={!canUpload || busy || propose.isPending || updateFeed.isPending}
          onClick={() => void upload.mutateAsync()}
          startIcon={busy ? <CircularProgress size={16} /> : undefined}
          data-testid="cst-bulk-upload-submit"
        >
          Validate
        </Button>
      </DialogActions>
    </Dialog>
  );
}
