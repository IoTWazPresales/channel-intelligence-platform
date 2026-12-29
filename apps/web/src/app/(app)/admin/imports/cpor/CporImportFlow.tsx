'use client';

/**
 * CPOR historical cases and CPOR payment evidence in the Import Centre (Warren 11 Dec 2026).
 *
 * Steps after "Import type": Template details → Upload file → Column mapping → Validate & resolve →
 * Apply. Shared pieces: `ImportFileUploadZone`, `CanonicalColumnMappingPanel`,
 * `ImportJobValidateProgressPanel`, the steward sections (shared engine) and background-task
 * registration. Backend: the existing CPOR routers and `/imports/jobs` (no new importer).
 */

import {
  Alert,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Stack,
  Typography,
} from '@mui/material';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useMemo, useRef, useState } from 'react';

import { registerClientBackgroundTask } from '@/features/background-tasks/backgroundTaskRegistry';
import { useImportJobProgressQuery } from '@/features/background-tasks/useImportJobProgressQuery';
import {
  CanonicalColumnMappingPanel,
  type CanonicalRequiredGroup,
} from '@/features/import-mapping/CanonicalColumnMappingPanel';
import { ImportJobValidateProgressPanel } from '@/features/import-steward/ImportJobValidateProgressPanel';
import { StewardLoadingCallout } from '@/features/import-steward/StewardLoadingCallout';
import { StewardPendingButton } from '@/features/import-steward/StewardPendingButton';
import { invalidateAfterCaseWrite } from '@/features/promotions-funding/calendarClashKeys';
import { apiGet, apiPost, apiPostFormData, safeDisplayError } from '@/lib/api';

import { ImportFileUploadZone } from '../ImportFileUploadZone';
import { CporCaseChecks, CporCaseGroups, CporHeldReasons } from './CporCaseGroups';
import { CporFileAccount, CporIgnoredCasesNote } from './CporFileAccount';
import { CporHistoricalImportJobResolutionSection } from './CporHistoricalImportJobResolutionSection';
import { CporPaymentImportJobResolutionSection } from './CporPaymentImportJobResolutionSection';
import {
  applyCporHistoricalJob,
  fetchCporHistoricalSummary,
  validateCporHistoricalJob,
} from './cporHistoricalImportApi';
import {
  CPOR_HISTORICAL_STEWARD_CONFIG,
  CPOR_PAYMENT_STEWARD_CONFIG,
  describeApply,
  invalidateCporHistoricalStewardQueries,
  type CporFileAccountData,
  type CporIgnoredCases,
} from './cporHistoricalSteward.config';
import { fetchCporMappingState, saveCporFieldMapping, type CporImportSlug } from './cporImportMappingApi';
import { CporPaymentAccount, CporPaymentApplied, describePaymentApply, paymentsToLoad } from './CporPaymentAccount';
import {
  applyCporPaymentJob,
  cporPaymentQueryKeys,
  fetchCporPaymentSummary,
  type CporPaymentApplyResult,
} from './cporPaymentImportApi';
import { CporPaymentLinks } from './CporPaymentLinks';

export const CPOR_IMPORT_SLUGS: ReadonlySet<string> = new Set(['cpor_historical_cases', 'cpor_payment_evidence']);

export function isCporImportSlug(slug: string | null | undefined): slug is CporImportSlug {
  return slug != null && CPOR_IMPORT_SLUGS.has(slug);
}

export const CPOR_IMPORT_STEPS = [
  'Import type',
  'Template details',
  'Upload file',
  'Column mapping',
  'Validate & resolve',
  'Apply',
];

/** Wizard step a CPOR job reopens at (`?job=`), from its stage. */
export function cporStepForJob(stage: string | null | undefined, status: string | null | undefined): number {
  const s = (stage ?? '').trim().toLowerCase();
  const st = (status ?? '').trim().toLowerCase();
  if (s === 'loaded' || (st === 'running' && (s === 'validated' || s === 'loaded'))) return 5;
  if (s === 'validated') return 4;
  if (st === 'running') return 4;
  return 3;
}

type CporImportTemplate = {
  slug: string;
  display_name: string;
  required_fields: string[];
  optional_fields: string[];
  accepted_file_types: string[];
};

type CporJob = {
  id: number;
  template_slug?: string | null;
  stage?: string | null;
  status?: string | null;
  file_name?: string | null;
  error_summary?: string | null;
  completed_at?: string | null;
  updated_at?: string | null;
  staged_metadata?: Record<string, unknown> | null;
};

const HISTORICAL_PHASES = [
  { id: 'queued', label: 'Queued' },
  { id: 'processing_rows', label: 'Read and check rows' },
  { id: 'applying_cases', label: 'Apply cases' },
  { id: 'complete', label: 'Complete' },
] as const;

const PAYMENT_PHASES = [
  { id: 'queued', label: 'Queued' },
  { id: 'processing_rows', label: 'Read and match rows' },
  { id: 'complete', label: 'Complete' },
] as const;

const PAYMENT_APPLY_PHASES = [
  { id: 'queued', label: 'Queued' },
  { id: 'applying_cases', label: 'Write payments' },
  { id: 'complete', label: 'Complete' },
] as const;

const COPY: Record<CporImportSlug, { what: string; noun: string }> = {
  cpor_historical_cases: {
    noun: 'historical cases',
    what:
      'Upload a past promotion or funding workbook (the latest report too). Check which column feeds each field, ' +
      'then validate: rows are staged and names matched to products, customers and distributors. Resolve the names ' +
      'that did not match, then apply. A case ID that already belongs to a case created in CIP is never ' +
      'overwritten: that case is reported as blocked and its rows stay staged. Products, customers and ' +
      'distributors are never created automatically.',
  },
  cpor_payment_evidence: {
    noun: 'payment evidence',
    what:
      'Upload a payment or credit-note report. Check which column feeds each field, then validate: rows are matched ' +
      'to cases by the same case ID, or an exact part of a combined one, and to customers and distributors by name. ' +
      'Resolve the names that did not match, then apply. A payment without a case still loads and can be linked when ' +
      'its case is in CIP. A case status in the file is kept as evidence only and never changes a case. A new case is ' +
      'made only where you choose one. Applying the same file again changes nothing.',
  },
};

/** Plain names for the template's field codes (same wording as the mapping step). */
const FIELD_NAMES: Record<string, string> = {
  case_code: 'Case ID',
  external_case_code: 'Case ID',
  customer_token: 'Customer (dealer / retailer)',
  sales_model_token: 'Sales model (product)',
  credit_note_id: 'Credit note ID',
  amount: 'Amount',
  payment_status: 'Payment status',
};

function fieldNames(codes: string[]): string {
  return codes.map((c) => FIELD_NAMES[c] ?? c.replace(/_/g, ' ')).join(', ') || '—';
}

/** The CPOR parsers read workbooks only (difference table X4): CSV is not offered. */
function workbookTypes(types: string[]): string[] {
  return types.filter((t) => t.trim().toLowerCase() !== '.csv');
}

function blockingErrorsFromJob(job: CporJob | undefined, slug: CporImportSlug): string[] {
  const meta = (job?.staged_metadata ?? {}) as Record<string, unknown>;
  const key = slug === 'cpor_historical_cases' ? 'cpor_historical' : 'cpor_payment_evidence';
  const block = (meta[key] ?? {}) as { blocking_errors?: Array<{ message?: string; code?: string }> };
  return (block.blocking_errors ?? []).map((e) => String(e.message ?? e.code ?? ''));
}

/** What changes when a sent validate or apply finishes (status, stage, timestamps, apply result). */
export function jobFingerprint(job: CporJob): string {
  const meta = (job.staged_metadata ?? {}) as Record<string, unknown>;
  const hist = (meta.cpor_historical ?? {}) as Record<string, unknown>;
  const paid = (meta.cpor_payment_evidence ?? {}) as Record<string, unknown>;
  return JSON.stringify([
    job.status ?? null,
    job.stage ?? null,
    job.completed_at ?? null,
    job.updated_at ?? null,
    hist.apply ?? null,
    paid.apply ?? null,
  ]);
}

export function CporImportFlow({
  template,
  activeStep,
  setActiveStep,
  jobId,
  setJobId,
  focusCode,
}: {
  template: CporImportTemplate;
  activeStep: number;
  setActiveStep: (step: number) => void;
  jobId: number | null;
  setJobId: (id: number | null) => void;
  focusCode?: string | null;
}) {
  const slug = template.slug as CporImportSlug;
  const historical = slug === 'cpor_historical_cases';
  const qc = useQueryClient();
  const [uploadZoneExpanded, setUploadZoneExpanded] = useState(true);
  const [mapDraft, setMapDraft] = useState<Record<string, string>>({});
  const [mapDraftJobId, setMapDraftJobId] = useState<number | null>(null);
  const [applyConfirmOpen, setApplyConfirmOpen] = useState(false);
  /** Job fingerprint when an async step was sent; null when nothing is awaited. */
  const [awaiting, setAwaiting] = useState<string | null>(null);
  const awaitingRef = useRef<string | null>(null);
  const startAwaiting = (current: CporJob | undefined) => {
    const fp = current ? jobFingerprint(current) : '';
    awaitingRef.current = fp;
    setAwaiting(fp);
    // Stop polling after 10 minutes if the job never changes (the bell keeps tracking the task).
    window.setTimeout(() => {
      if (awaitingRef.current === fp) {
        awaitingRef.current = null;
        setAwaiting(null);
      }
    }, 600_000);
  };

  const { data: sources } = useQuery({
    queryKey: ['import-sources', slug],
    queryFn: ({ signal }) =>
      apiGet<{ id: number }[]>(`/api/v1/imports/sources?template_slug=${encodeURIComponent(slug)}`, { signal }),
  });
  const sourceId = sources?.[0]?.id ?? null;

  const jobQuery = useQuery({
    queryKey: ['import-job', jobId, 'cpor'],
    enabled: jobId != null,
    queryFn: ({ signal }) => apiGet<CporJob>(`/api/v1/imports/jobs/${jobId}`, { signal }),
    // Poll while a step runs, and after an async validate/apply is sent until the job shows it finished
    // (a fast worker can finish before the first poll ever sees "running").
    refetchInterval: (q) =>
      (q.state.data?.status ?? '').trim().toLowerCase() === 'running' || awaitingRef.current != null ? 1500 : false,
  });
  const job = jobQuery.data;
  const jobStage = (job?.stage ?? '').trim().toLowerCase();
  const jobStatus = (job?.status ?? '').trim().toLowerCase();
  const jobRunning = jobStatus === 'running' || (awaiting != null && (jobStatus === 'pending' || jobStatus === 'queued'));
  const jobFailed = !jobRunning && (jobStatus === 'failed' || jobStage === 'failed');
  const jobValidated = jobStage === 'validated' || jobStage === 'loaded';

  const { data: progress } = useImportJobProgressQuery(jobId, {
    enabled: jobRunning,
    kind: historical ? 'cpor_historical_import' : 'cpor_payment_import',
  });

  // Refresh steward + case data once a sent step settles: the job is not running and differs from
  // what it was when the step was sent.
  useEffect(() => {
    if (awaiting == null || jobId == null || !job || jobRunning) return;
    if (jobFingerprint(job) === awaiting) return;
    awaitingRef.current = null;
    setAwaiting(null);
    if (historical) {
      invalidateCporHistoricalStewardQueries(qc, jobId);
    } else {
      void qc.invalidateQueries({ queryKey: CPOR_PAYMENT_STEWARD_CONFIG.summaryQueryKey(jobId) });
    }
    void qc.invalidateQueries({ queryKey: ['import-jobs'] });
    if (jobStage === 'loaded') {
      void invalidateAfterCaseWrite(qc);
      // New cases can fit payments that are in CIP, and new payments can wait for a case.
      void qc.invalidateQueries({ queryKey: cporPaymentQueryKeys.links });
    }
  }, [awaiting, job, jobRunning, jobId, historical, qc, jobStage]);

  const mappingQuery = useQuery({
    queryKey: ['cpor-import-mapping-state', slug, jobId],
    enabled: jobId != null && activeStep === 3,
    queryFn: ({ signal }) => fetchCporMappingState(slug, jobId!, signal),
  });
  const mapping = mappingQuery.data;
  useEffect(() => {
    if (mapping && mapDraftJobId !== mapping.job_id) {
      setMapDraft(mapping.draft);
      setMapDraftJobId(mapping.job_id);
    }
  }, [mapping, mapDraftJobId]);
  const mapDirty = useMemo(() => {
    if (!mapping) return false;
    const a = mapDraft;
    const b = mapping.draft;
    const keys = new Set([...Object.keys(a), ...Object.keys(b)]);
    return [...keys].some((k) => (a[k] ?? '') !== (b[k] ?? '')) || !mapping.saved;
  }, [mapDraft, mapping]);
  const requiredGroups: CanonicalRequiredGroup[] = useMemo(
    () =>
      (mapping?.targets ?? [])
        .filter((t) => t.required)
        .map((t) => ({ id: t.value, label: t.label, anyOf: [t.value] })),
    [mapping?.targets],
  );
  const requiredMissing = useMemo(() => {
    const mapped = new Set(Object.values(mapDraft).filter(Boolean));
    return (mapping?.required_fields ?? []).filter((f) => !mapped.has(f));
  }, [mapDraft, mapping?.required_fields]);

  // Changed by matching on the same screen: the number of ready cases is current once this is read again.
  const historicalSummary = useQuery({
    queryKey: CPOR_HISTORICAL_STEWARD_CONFIG.summaryQueryKey(jobId ?? 0),
    enabled: historical && jobId != null && jobValidated,
    queryFn: ({ signal }) => fetchCporHistoricalSummary(jobId!, signal),
  });
  const paymentSummary = useQuery({
    queryKey: CPOR_PAYMENT_STEWARD_CONFIG.summaryQueryKey(jobId ?? 0),
    enabled: !historical && jobId != null && jobValidated,
    queryFn: ({ signal }) => fetchCporPaymentSummary(jobId!, signal),
  });

  const upload = useMutation({
    mutationFn: async (file: File) => {
      if (sourceId == null) throw new Error('No source is set up for this import type.');
      const fd = new FormData();
      fd.append('source_id', String(sourceId));
      fd.append('file', file);
      fd.append('run_sync', 'false');
      fd.append('import_mode', 'validate');
      return apiPostFormData<{ id: number }>('/api/v1/imports/jobs', fd);
    },
    onSuccess: (res) => {
      setJobId(res.id);
      setMapDraftJobId(null);
      setUploadZoneExpanded(false);
      void qc.invalidateQueries({ queryKey: ['import-jobs'] });
      setActiveStep(3);
    },
  });

  const validate = useMutation({
    mutationFn: async () => {
      if (jobId == null) throw new Error('No import job');
      if (mapping?.editable) await saveCporFieldMapping(slug, jobId, mapDraft);
      return historical
        ? validateCporHistoricalJob(jobId)
        : apiPost<{ async: boolean; task_id: string | null }>(`/api/v1/imports/jobs/${jobId}/process`, {});
    },
    onMutate: () => ({ baseline: job }),
    onSuccess: (res, _vars, ctx) => {
      startAwaiting(ctx?.baseline);
      if (jobId != null && res.task_id) {
        registerClientBackgroundTask({
          taskId: res.task_id,
          importJobId: jobId,
          kind: historical ? 'cpor_historical_import' : 'cpor_payment_import',
          label: `CPOR ${COPY[slug].noun} validate #${jobId}`,
        });
      }
      void qc.invalidateQueries({ queryKey: ['import-job', jobId, 'cpor'] });
      void qc.invalidateQueries({ queryKey: ['cpor-import-mapping-state', slug, jobId] });
      setActiveStep(4);
    },
  });

  const apply = useMutation({
    mutationFn: async () => {
      if (jobId == null) throw new Error('No import job');
      return historical
        ? applyCporHistoricalJob(jobId, historicalSummary.data?.revision)
        : applyCporPaymentJob(jobId, paymentSummary.data?.revision);
    },
    onError: () => {
      // Refused because the list is old, or already running: show the numbers as they are now.
      if (jobId == null) return;
      if (historical) invalidateCporHistoricalStewardQueries(qc, jobId);
      else void qc.invalidateQueries({ queryKey: CPOR_PAYMENT_STEWARD_CONFIG.summaryQueryKey(jobId) });
    },
    onMutate: () => ({ baseline: job }),
    onSuccess: (res, _vars, ctx) => {
      setApplyConfirmOpen(false);
      if (res.async) startAwaiting(ctx?.baseline);
      if (res.task_id && jobId != null) {
        registerClientBackgroundTask({
          taskId: res.task_id,
          importJobId: jobId,
          kind: historical ? 'cpor_historical_import' : 'cpor_payment_import',
          label: `CPOR ${COPY[slug].noun} apply #${jobId}`,
        });
      }
      void qc.invalidateQueries({ queryKey: ['import-job', jobId, 'cpor'] });
      void qc.invalidateQueries({ queryKey: ['import-jobs'] });
    },
  });

  const ignoredCases = historicalSummary.data?.ignored;
  const ignoredText = ignoredCases?.names.length
    ? ` ${ignoredCases.names.length} name(s) are ignored: ${ignoredCases.cases_left_out.length} case(s) do not load and ` +
      `${Object.keys(ignoredCases.cases_partly).length} load without some rows.`
    : '';
  const blockingErrors = blockingErrorsFromJob(job, slug);
  const histApply = ((job?.staged_metadata?.cpor_historical as Record<string, unknown> | undefined)?.apply ?? null) as
    | {
        applied_cases?: number;
        blocked_cases?: number;
        outcomes?: { created: number; updated: number; source_record_only: number; unchanged: number };
        ignored?: CporIgnoredCases;
        file_account?: CporFileAccountData;
      }
    | null;
  const paymentApplied = ((job?.staged_metadata?.cpor_payment_evidence as Record<string, unknown> | undefined)?.apply ??
    null) as CporPaymentApplyResult | null;
  const paymentAccount = paymentSummary.data?.file_account;
  const toLoad = paymentsToLoad(paymentAccount);
  const jobStarted = ({ importJobId, taskId }: { importJobId: number; taskId?: string | null }) => {
    if (taskId) {
      registerClientBackgroundTask({
        taskId,
        importJobId,
        kind: historical ? 'cpor_historical_import' : 'cpor_payment_import',
        label: `CPOR ${COPY[slug].noun} #${importJobId}`,
      });
    }
    startAwaiting(job);
    void qc.invalidateQueries({ queryKey: ['import-job', jobId, 'cpor'] });
  };

  const fileTypes = workbookTypes(template.accepted_file_types);
  const accept = fileTypes.join(',');

  return (
    <Stack spacing={2} data-testid={`cpor-import-flow-${slug}`}>
      {activeStep === 1 ? (
        <Stack spacing={2} data-testid="cpor-import-template-details">
          <Typography variant="body2">
            Selected type: <strong>{template.display_name}</strong>
          </Typography>
          <Typography variant="body2">
            <strong>Required:</strong> {fieldNames(template.required_fields)}
          </Typography>
          <Typography variant="body2">
            <strong>Optional:</strong> {fieldNames(template.optional_fields)}
          </Typography>
          <Typography variant="body2">
            <strong>Accepted files:</strong> {fileTypes.join(', ')}
          </Typography>
          <Typography variant="body2" color="text.secondary">
            <strong>What happens:</strong> {COPY[slug].what}
          </Typography>
          <Stack direction="row" spacing={1}>
            <Button onClick={() => setActiveStep(0)}>Back</Button>
            <Button variant="contained" onClick={() => setActiveStep(2)} data-testid="cpor-import-details-next">
              Next
            </Button>
          </Stack>
        </Stack>
      ) : null}

      {activeStep === 2 ? (
        <Stack spacing={2}>
          {sources && sourceId == null ? (
            <Alert severity="warning">No source is set up for this import type. Ask an admin to seed the default sources.</Alert>
          ) : null}
          <ImportFileUploadZone
            boundJobId={jobId}
            boundJobFileName={job?.file_name ?? null}
            boundJobStage={job?.stage ?? null}
            expanded={uploadZoneExpanded || jobId == null}
            onExpandedChange={setUploadZoneExpanded}
            canUpload={sourceId != null}
            pending={upload.isPending}
            error={upload.isError ? safeDisplayError(upload.error) : null}
            onFile={(f) => {
              if (f) upload.mutate(f);
            }}
            title={`Drop the ${COPY[slug].noun} workbook here`}
            subtitle={`Accepted: ${fileTypes.join(', ')}. Validation stages rows for review before apply.`}
            testIdPrefix="cpor-import-upload"
            accept={accept}
          />
          <Stack direction="row" spacing={1}>
            <Button onClick={() => setActiveStep(1)}>Back</Button>
            <Button variant="contained" disabled={jobId == null} onClick={() => setActiveStep(3)}>
              Next: column mapping
            </Button>
          </Stack>
        </Stack>
      ) : null}

      {activeStep === 3 && jobId != null ? (
        <Stack spacing={2} data-testid="cpor-import-mapping-step">
          {mappingQuery.isLoading ? (
            <StewardLoadingCallout message="Reading the workbook columns…" testId="cpor-import-mapping-loading" />
          ) : null}
          {mappingQuery.isError ? (
            <Alert severity="error">The columns could not be read: {safeDisplayError(mappingQuery.error)}</Alert>
          ) : null}
          {mapping ? (
            <>
              <Typography variant="body2" color="text.secondary">
                Sheets read: {mapping.sheets.map((s) => s.sheet).join(', ') || 'none'} (stored layout{' '}
                {mapping.profile_name ?? mapping.profile_code ?? '—'}). Each field reads the column chosen here.
              </Typography>
              {mapping.sheets.length === 0 ? (
                <Alert severity="warning">
                  None of this workbook&apos;s sheets is one the stored layout reads, so there is nothing to map. Check
                  that this is the right file for {template.display_name}.
                </Alert>
              ) : null}
              {!mapping.editable ? (
                <Alert severity="info">
                  This file was validated with the mapping below. Upload the file again to change it.
                </Alert>
              ) : null}
              <CanonicalColumnMappingPanel
                fileHeaders={mapping.file_headers}
                draft={mapDraft}
                onChange={setMapDraft}
                targetOptions={mapping.targets.map((t) => ({
                  value: t.value,
                  label: t.label,
                  description: t.required ? 'Required' : undefined,
                }))}
                columnSamples={mapping.column_samples}
                requiredGroups={requiredGroups}
                dirty={mapping.editable && mapDirty}
                disabled={!mapping.editable || validate.isPending}
                testIdPrefix="cpor-import-map"
              />
            </>
          ) : null}
          {validate.isError ? <Alert severity="error">{safeDisplayError(validate.error)}</Alert> : null}
          <Stack direction="row" spacing={1}>
            <Button onClick={() => setActiveStep(2)}>Back</Button>
            {mapping?.editable ? (
              <StewardPendingButton
                variant="contained"
                pending={validate.isPending}
                pendingLabel="Starting…"
                disabled={requiredMissing.length > 0 || mapping.sheets.length === 0}
                onClick={() => validate.mutate()}
                data-testid="cpor-import-validate"
              >
                Save mapping and validate
              </StewardPendingButton>
            ) : (
              <Button variant="contained" disabled={!mapping} onClick={() => setActiveStep(4)}>
                Next: validate & resolve
              </Button>
            )}
          </Stack>
        </Stack>
      ) : null}

      {activeStep === 4 && jobId != null ? (
        <Stack spacing={2} data-testid="cpor-import-validate-step">
          {jobRunning || !job ? (
            <ImportJobValidateProgressPanel
              progress={progress}
              isRunning={jobRunning}
              title={`Validating ${COPY[slug].noun}`}
              phases={historical ? HISTORICAL_PHASES : PAYMENT_PHASES}
              phaseDescriptions={{
                queued: 'Waiting for the worker to pick up the file.',
                processing_rows: 'Reading the workbook, staging rows and matching names.',
                complete: 'Validation finished.',
              }}
            />
          ) : null}
          {jobFailed && !jobRunning ? (
            <Alert severity="error" data-testid="cpor-import-validate-failed">
              Validation failed{job?.error_summary ? `: ${job.error_summary}` : '.'}
              {blockingErrors.length > 1 ? ` (${blockingErrors.slice(1).join('; ')})` : ''} Check the column mapping
              and validate again.
              <Button size="small" sx={{ ml: 1 }} onClick={() => setActiveStep(3)}>
                Back to column mapping
              </Button>
            </Alert>
          ) : null}
          {jobValidated && !jobRunning ? (
            historical ? (
              <CporHistoricalImportJobResolutionSection
                importJobId={jobId}
                pipelineRunning={jobRunning}
                onAsyncPipelineStarted={jobStarted}
              />
            ) : (
              <CporPaymentImportJobResolutionSection
                key={jobId}
                importJobId={jobId}
                focusCode={focusCode}
                pipelineRunning={jobRunning}
                onAsyncPipelineStarted={jobStarted}
              />
            )
          ) : null}
          <Stack direction="row" spacing={1}>
            <Button onClick={() => setActiveStep(3)} disabled={jobRunning}>
              Back
            </Button>
            <Button
              variant="contained"
              disabled={!jobValidated || jobRunning}
              onClick={() => setActiveStep(5)}
              data-testid="cpor-import-next-apply"
            >
              Next: apply
            </Button>
          </Stack>
        </Stack>
      ) : null}

      {activeStep === 5 && jobId != null ? (
        <Stack spacing={2} data-testid="cpor-import-apply-step">
          {historical && historicalSummary.data ? (
            <Alert severity="info" data-testid="cpor-import-apply-summary">
              <CporCaseGroups summary={historicalSummary.data} />
              {describeApply(historicalSummary.data).count < 1 ? (
                <Typography variant="body2" data-testid="cpor-nothing-to-load">
                  Nothing is left to load{historicalSummary.data.cases_blocked ? '. Resolve the held cases to load them.' : '.'}
                </Typography>
              ) : null}
              <CporHeldReasons summary={historicalSummary.data} />
              <CporCaseChecks title="Loaded cases that need a check" groups={historicalSummary.data.loaded_checks} />
              <CporCaseChecks
                title="Ready cases: what to know before you apply"
                groups={historicalSummary.data.ready_checks}
              />
              <CporIgnoredCasesNote ignored={historicalSummary.data.ignored} />
              <CporFileAccount account={historicalSummary.data.file_account} />
            </Alert>
          ) : null}
          {historical && !historicalSummary.data ? (
            historicalSummary.isError ? (
              <Alert severity="error">{safeDisplayError(historicalSummary.error)}</Alert>
            ) : (
              <Typography variant="body2" role="status">Counting the cases in this file…</Typography>
            )
          ) : null}
          {!historical && paymentAccount ? (
            <Alert severity="info" data-testid="cpor-import-apply-summary">
              <CporPaymentAccount account={paymentAccount} />
            </Alert>
          ) : null}
          {!historical && !paymentAccount ? (
            paymentSummary.isError ? (
              <Alert severity="error">{safeDisplayError(paymentSummary.error)}</Alert>
            ) : (
              <Typography variant="body2" role="status">Counting the payments in this file…</Typography>
            )
          ) : null}

          {jobRunning ? (
            <ImportJobValidateProgressPanel
              progress={progress}
              isRunning
              title={`Applying ${COPY[slug].noun}`}
              phases={historical ? HISTORICAL_PHASES : PAYMENT_APPLY_PHASES}
              phaseDescriptions={{
                queued: 'Waiting for the worker to pick up the apply.',
                applying_cases: historical ? 'Writing ready cases and their lines.' : 'Writing the payments and their cases.',
                complete: 'Apply finished.',
              }}
            />
          ) : null}

          {historical && histApply && !jobRunning ? (
            <Alert
              severity={(histApply.blocked_cases ?? 0) > 0 ? 'warning' : 'success'}
              data-testid="cpor-import-apply-result"
            >
              Last apply: {histApply.applied_cases ?? 0} case(s) loaded, {histApply.blocked_cases ?? 0} held.
              {histApply.outcomes ? (
                <Typography variant="body2" data-testid="cpor-import-apply-outcomes">
                  {histApply.outcomes.created} created · {histApply.outcomes.updated} updated ·{' '}
                  {histApply.outcomes.source_record_only} with only the file record updated ·{' '}
                  {histApply.outcomes.unchanged} unchanged
                </Typography>
              ) : null}
              <CporIgnoredCasesNote ignored={histApply.ignored} />
              <CporFileAccount account={histApply.file_account} applied />
            </Alert>
          ) : null}
          {!historical && paymentApplied && !jobRunning ? <CporPaymentApplied result={paymentApplied} /> : null}
          {!jobRunning && jobStage === 'loaded' ? <CporPaymentLinks onlyWhenFound={historical} /> : null}
          {apply.isError ? <Alert severity="error">{safeDisplayError(apply.error)}</Alert> : null}

          <Stack direction="row" spacing={1}>
            <Button onClick={() => setActiveStep(4)} disabled={jobRunning || apply.isPending}>
              Back to validate & resolve
            </Button>
            <Button
              variant="contained"
              color="warning"
              disabled={
                jobRunning ||
                apply.isPending ||
                !jobValidated ||
                (historical && (historicalSummary.isFetching ||
                    !historicalSummary.data ||
                    describeApply(historicalSummary.data).count < 1)) ||
                (!historical && (paymentSummary.isFetching || !toLoad))
              }
              onClick={() => setApplyConfirmOpen(true)}
              data-testid="cpor-import-apply"
            >
              {historical
                ? !historicalSummary.data
                  ? 'Apply'
                  : describeApply(historicalSummary.data).button
                : toLoad ? `Apply ${toLoad.toLocaleString('en-US')} payment(s)` : 'Nothing to apply'}
            </Button>
          </Stack>

          <Dialog open={applyConfirmOpen} onClose={() => setApplyConfirmOpen(false)} data-testid="cpor-import-apply-dialog">
            <DialogTitle>Apply {COPY[slug].noun}?</DialogTitle>
            <DialogContent>
              <Typography variant="body2">
                {historical
                  ? `${historicalSummary.data ? describeApply(historicalSummary.data).text : ''} Held cases stay held. A case created in CIP is never overwritten.${ignoredText}`
                  : `${paymentAccount ? describePaymentApply(paymentAccount) : ''} Payments that are in CIP already and did not change stay as they are. No case status changes.`}
              </Typography>
            </DialogContent>
            <DialogActions>
              <Button onClick={() => setApplyConfirmOpen(false)} disabled={apply.isPending}>
                Cancel
              </Button>
              <StewardPendingButton
                variant="contained"
                color="warning"
                pending={apply.isPending}
                pendingLabel="Applying…"
                onClick={() => apply.mutate()}
                data-testid="cpor-import-apply-confirm"
              >
                Apply
              </StewardPendingButton>
            </DialogActions>
          </Dialog>
        </Stack>
      ) : null}
    </Stack>
  );
}
