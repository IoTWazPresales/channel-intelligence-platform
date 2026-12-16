export type ShipmentWizardJobSnapshot = {
  stage: string;
  status: string;
  importMode?: string | null;
  errorSummary?: string | null;
};

/** Exact `error_summary` written by `cancel_import_job_sync`. */
export const SHIPMENT_CANCELLED_BY_USER = 'Cancelled by user';

/** A late validate/apply response may arm the wizard poll only for the job still on screen. */
export function shipmentAttemptMayArmPolling(
  focusedJobId: number | null,
  responseJobId: number
): boolean {
  return focusedJobId != null && focusedJobId === responseJobId;
}

const PRE_VALIDATE_STAGES = new Set(['shipment_mapping_ready', 'mapped', 'uploaded', 'headers_ready']);

/** Phases the validate worker emits before the job row itself is terminal. `complete` is not one of them. */
const ACTIVE_VALIDATE_PHASES = new Set(['queued', 'processing_rows', 'writing_shipment_lines']);

export type ShipmentOperatorState =
  | 'upload'
  | 'mapping'
  | 'validating'
  | 'applying'
  | 'validated'
  | 'review_required'
  | 'ready_to_apply'
  | 'applied'
  | 'failed'
  | 'cancelled'
  | 'completed_with_errors';

export type ShipmentOperatorView = {
  state: ShipmentOperatorState;
  wizardStep: number | null;
  /** Validate rail, including Write evidence. Never on during apply or after the job row is terminal. */
  showValidateProgress: boolean;
  /**
   * Phase to paint on that rail.
   * Null when the payload is not from this attempt, the job is no longer running,
   * or the phase is a terminal marker (`complete` / `failed` / `loaded`).
   * Percent complete is intentionally not an input.
   */
  visibleProgressPhase: string | null;
  pollIntervalMs: number | false;
  showSteward: boolean;
  /** Stage `validated` and not applying. A needs-review count does not clear this. */
  applyEnabled: boolean;
  validationComplete: boolean;
};

function norm(value: string | null | undefined): string {
  return (value || '').trim().toLowerCase();
}

function stageOf(job: ShipmentWizardJobSnapshot): string {
  return (job.stage || '').trim();
}

export function shipmentJobIsCancelled(job: ShipmentWizardJobSnapshot): boolean {
  return (
    (job.errorSummary || '').trim() === SHIPMENT_CANCELLED_BY_USER &&
    (norm(job.status) === 'failed' || stageOf(job) === 'failed')
  );
}

/** True when validate has finished and steward/summary can mount. Failure and cancel are not success. */
export function shipmentJobHasValidationComplete(snapshot: ShipmentWizardJobSnapshot): boolean {
  const stage = stageOf(snapshot);
  const status = norm(snapshot.status);
  if (status === 'running') return false;
  if (shipmentJobIsCancelled(snapshot)) return false;
  if (status === 'failed' || stage === 'failed') return false;
  if (PRE_VALIDATE_STAGES.has(stage)) return false;
  if (stage === 'validated' || stage === 'loaded') return true;
  if (status === 'completed' || status === 'completed_with_errors') return true;
  return false;
}

/** True while the shipment job row says the worker is still in this attempt. */
export function shipmentPipelineInFlight(snapshot: ShipmentWizardJobSnapshot): boolean {
  return norm(snapshot.status) === 'running';
}

/**
 * Map shipment server job state to wizard step indices (`stepsShipmentEvidence`):
 * 3 upload · 4 column mapping · 5 validate & resolve · 6 apply.
 * Apply keeps stage `validated` while status is `running`; that opens step 6.
 */
export function shipmentWizardActiveStepFromServer(snapshot: ShipmentWizardJobSnapshot): number | null {
  const stage = stageOf(snapshot);
  const status = norm(snapshot.status);
  const mode = norm(snapshot.importMode);

  if (stage === 'loaded') return 6;
  if (status === 'running' && mode === 'apply') return 6;
  if (status === 'running') return 5;
  if (stage === 'failed' || status === 'failed') return 5;
  if (stage === 'shipment_mapping_ready' || stage === 'mapped') return 4;
  if (shipmentJobHasValidationComplete(snapshot)) return 5;
  if (stage === 'uploaded' || stage === 'headers_ready') return 3;
  return null;
}

const IDLE_UPLOAD: ShipmentOperatorView = {
  state: 'upload',
  wizardStep: null,
  showValidateProgress: false,
  visibleProgressPhase: null,
  pollIntervalMs: false,
  showSteward: false,
  applyEnabled: false,
  validationComplete: false,
};

/**
 * One operator view for inbound_shipments.
 * Readiness comes from the job row plus the needs-review count. A progress percent,
 * a cached `complete` phase, or a previous terminal row does not finish a new attempt.
 */
export function shipmentOperatorView(input: {
  job: ShipmentWizardJobSnapshot | null;
  attempt: 'validate' | 'apply' | null;
  /** False while the job query is still the previous attempt's response. */
  attemptSnapshotReady: boolean;
  progressPhase: string | null;
  progressFromThisAttempt: boolean;
  /** Null until this attempt's tab-counts response is in. Null is not zero. */
  needsReviewCount: number | null;
}): ShipmentOperatorView {
  const { job, attempt, attemptSnapshotReady, progressPhase, progressFromThisAttempt, needsReviewCount } = input;

  if (attempt && !attemptSnapshotReady) {
    const applying = attempt === 'apply';
    return {
      state: applying ? 'applying' : 'validating',
      wizardStep: applying ? 6 : 5,
      showValidateProgress: !applying,
      visibleProgressPhase: null,
      pollIntervalMs: 1500,
      showSteward: false,
      applyEnabled: false,
      validationComplete: false,
    };
  }

  if (!job) return IDLE_UPLOAD;

  const stage = stageOf(job);
  const status = norm(job.status);
  const mode = norm(job.importMode);
  const running = status === 'running';
  const phase = (progressPhase || '').trim();
  const visiblePhase =
    progressFromThisAttempt && running && mode !== 'apply' && attempt !== 'apply' && ACTIVE_VALIDATE_PHASES.has(phase)
      ? phase
      : null;

  if (stage === 'loaded' && !running) {
    return {
      state: status === 'completed_with_errors' ? 'completed_with_errors' : 'applied',
      wizardStep: 6,
      showValidateProgress: false,
      visibleProgressPhase: null,
      pollIntervalMs: false,
      showSteward: false,
      applyEnabled: false,
      validationComplete: true,
    };
  }

  if (running && (mode === 'apply' || attempt === 'apply')) {
    return {
      state: 'applying',
      wizardStep: 6,
      showValidateProgress: false,
      visibleProgressPhase: null,
      pollIntervalMs: 1500,
      showSteward: false,
      applyEnabled: false,
      validationComplete: stage === 'validated',
    };
  }

  // The claim has not moved the row yet. A completed mapping-ready record is the previous attempt.
  if (attempt === 'validate' && !running && (PRE_VALIDATE_STAGES.has(stage) || stage === '')) {
    return {
      state: 'validating',
      wizardStep: 5,
      showValidateProgress: true,
      visibleProgressPhase: null,
      pollIntervalMs: 1500,
      showSteward: false,
      applyEnabled: false,
      validationComplete: false,
    };
  }

  if (running) {
    return {
      state: 'validating',
      wizardStep: 5,
      showValidateProgress: true,
      visibleProgressPhase: visiblePhase,
      pollIntervalMs: 1500,
      showSteward: false,
      applyEnabled: false,
      validationComplete: false,
    };
  }

  if (shipmentJobIsCancelled(job)) {
    return {
      state: 'cancelled',
      wizardStep: 5,
      showValidateProgress: false,
      visibleProgressPhase: null,
      pollIntervalMs: false,
      showSteward: false,
      applyEnabled: false,
      validationComplete: false,
    };
  }

  if (status === 'failed' || stage === 'failed' || status === 'interrupted' || status === 'commit_failed') {
    return {
      state: 'failed',
      wizardStep: 5,
      showValidateProgress: false,
      visibleProgressPhase: null,
      pollIntervalMs: false,
      showSteward: false,
      applyEnabled: false,
      validationComplete: false,
    };
  }

  if (stage === 'shipment_mapping_ready' || stage === 'mapped') {
    return {
      state: 'mapping',
      wizardStep: 4,
      showValidateProgress: false,
      visibleProgressPhase: null,
      pollIntervalMs: false,
      showSteward: false,
      applyEnabled: false,
      validationComplete: false,
    };
  }

  if (stage === 'uploaded' || stage === 'headers_ready') {
    return {
      state: 'upload',
      wizardStep: 3,
      showValidateProgress: false,
      visibleProgressPhase: null,
      pollIntervalMs: false,
      showSteward: false,
      applyEnabled: false,
      validationComplete: false,
    };
  }

  if (stage === 'validated' || status === 'completed' || status === 'completed_with_errors') {
    let state: ShipmentOperatorState = 'validated';
    if (status === 'completed_with_errors') state = 'completed_with_errors';
    else if (needsReviewCount == null) state = 'validated';
    else if (needsReviewCount > 0) state = 'review_required';
    else state = 'ready_to_apply';
    return {
      state,
      wizardStep: 5,
      showValidateProgress: false,
      visibleProgressPhase: null,
      pollIntervalMs: false,
      showSteward: stage === 'validated',
      applyEnabled: stage === 'validated',
      validationComplete: true,
    };
  }

  return IDLE_UPLOAD;
}

/** Poll interval for one dedicated shipment attempt query. A pre-attempt snapshot keeps polling. */
export function shipmentAttemptPollIntervalMs(
  job: ShipmentWizardJobSnapshot | null | undefined,
  attempt: 'validate' | 'apply',
  snapshotFromThisAttempt: boolean
): number | false {
  return shipmentOperatorView({
    job: job ?? null,
    attempt,
    attemptSnapshotReady: Boolean(snapshotFromThisAttempt && job),
    progressPhase: null,
    progressFromThisAttempt: false,
    needsReviewCount: null,
  }).pollIntervalMs;
}

/** A dedicated attempt snapshot is current only for this job and this attempt. */
export function shipmentAttemptSnapshotCurrent(
  snapshot: { id?: number } | null | undefined,
  jobId: number | null,
  dataUpdatedAt: number,
  attemptStartedAt: number
): boolean {
  if (!snapshot || jobId == null || snapshot.id !== jobId) return false;
  if (attemptStartedAt > 0 && dataUpdatedAt < attemptStartedAt) return false;
  return true;
}

/**
 * One job row for the wizard.
 * An in-flight apply or validate uses only that attempt's fresh snapshot.
 * Otherwise the focused job query wins. A disabled attempt cache is not a fallback.
 */
export function shipmentAuthoritativeJob<T>(input: {
  applyAsync: boolean;
  validateAsync: boolean;
  freshApply: T | null;
  freshValidate: T | null;
  focusedJob: T | null;
}): T | null {
  if (input.applyAsync) return input.freshApply;
  if (input.validateAsync) return input.freshValidate;
  return input.focusedJob;
}

/**
 * Which shipment job the wizard is operating on.
 * A task click or reload changes `urlJobId` and wins.
 * A file uploaded in this visit wins only while the URL is still the one that was open when that upload finished.
 */
export function shipmentFocusedJobId(args: {
  urlJobId: number | null;
  lastJobId: number | null;
  sessionUploadJobId: number | null;
  urlJobIdWhenUploadFinished: number | null;
}): number | null {
  const { urlJobId, lastJobId, sessionUploadJobId, urlJobIdWhenUploadFinished } = args;
  const urlMovedSinceUpload =
    sessionUploadJobId != null && urlJobId !== urlJobIdWhenUploadFinished && urlJobId !== sessionUploadJobId;
  if (sessionUploadJobId != null && !urlMovedSinceUpload) return sessionUploadJobId;
  if (urlJobId != null) return urlJobId;
  return lastJobId;
}

/**
 * Apply a server-derived wizard step once per change.
 * When the derived step is unchanged, the user's Back click stays where they put it.
 * A validate/apply attempt does not get pulled back to mapping by a stale pre-validate row.
 */
export function shipmentStepAfterServerDerivation(args: {
  remembered: { jobId: number | null; step: number | null };
  jobId: number;
  derived: number | null;
  userStep: number;
  holdBelowValidate: boolean;
}): { remembered: { jobId: number | null; step: number | null }; applyStep: number | null } {
  const { remembered, jobId, derived, userStep, holdBelowValidate } = args;
  if (derived == null) {
    return {
      remembered: remembered.jobId === jobId ? remembered : { jobId, step: null },
      applyStep: null,
    };
  }
  if (holdBelowValidate && userStep >= 5 && derived < 5) {
    return { remembered, applyStep: null };
  }
  if (remembered.jobId === jobId && remembered.step === derived) {
    return { remembered, applyStep: null };
  }
  return { remembered: { jobId, step: derived }, applyStep: derived };
}

/** Import Center deep link. Prefer `job`, then the task-menu and dashboard aliases. */
export function readImportJobIdParam(params: { get(name: string): string | null }): number | null {
  for (const key of ['job', 'job_id', 'jobId'] as const) {
    const raw = params.get(key);
    if (raw == null || raw.trim() === '') continue;
    const n = Number(raw);
    if (Number.isInteger(n) && n > 0) return n;
    return null;
  }
  return null;
}

/** Sum of `needs_review` across the tab-counts payload. Missing payload is null, not zero. */
export function sumShipmentNeedsReview(
  counts: Record<string, { needs_review?: number } | undefined> | null | undefined
): number | null {
  if (!counts) return null;
  let total = 0;
  for (const row of Object.values(counts)) {
    total += row?.needs_review ?? 0;
  }
  return total;
}

export function shipmentOutcomeCopy(
  state: ShipmentOperatorState,
  needsReviewCount: number | null
): { severity: 'success' | 'info' | 'warning' | 'error'; title: string } | null {
  const names =
    needsReviewCount == null
      ? null
      : `${needsReviewCount} name${needsReviewCount === 1 ? '' : 's'}`;
  switch (state) {
    case 'review_required':
      return {
        severity: 'warning',
        title: `Review required. ${names} still need a decision. Apply stays available; unresolved names are not a block.`,
      };
    case 'ready_to_apply':
      return { severity: 'success', title: 'Ready to apply. No names are waiting for review.' };
    case 'validated':
      return { severity: 'info', title: 'Validation finished. Checking which names still need review.' };
    case 'completed_with_errors':
      return {
        severity: 'warning',
        title:
          names && needsReviewCount
            ? `Validation finished with errors. ${names} still need a decision. Apply stays available when the stage is validated.`
            : 'Validation finished with errors. Review the job error before applying.',
      };
    case 'failed':
      return { severity: 'error', title: 'Validation failed. This run did not finish successfully.' };
    case 'cancelled':
      return { severity: 'info', title: 'Cancelled. Run validation again when you want to continue.' };
    default:
      return null;
  }
}
