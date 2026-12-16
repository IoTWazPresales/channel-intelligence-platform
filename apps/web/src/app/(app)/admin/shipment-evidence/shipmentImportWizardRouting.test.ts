import { describe, expect, it } from 'vitest';

import { backgroundTaskHref } from '@/features/background-tasks/backgroundTaskHref';

import {
  readImportJobIdParam,
  shipmentAttemptMayArmPolling,
  shipmentAttemptPollIntervalMs,
  shipmentAttemptSnapshotCurrent,
  shipmentAuthoritativeJob,
  shipmentFocusedJobId,
  shipmentJobHasValidationComplete,
  shipmentOperatorView,
  shipmentOutcomeCopy,
  shipmentPipelineInFlight,
  shipmentStepAfterServerDerivation,
  shipmentWizardActiveStepFromServer,
  sumShipmentNeedsReview,
} from './shipmentImportWizardRouting';
import { filterShipmentStewardCandidates } from './shipmentStewardCandidateFilterLogic';

describe('shipmentImportWizardRouting', () => {
  it('maps loaded to apply step', () => {
    expect(shipmentWizardActiveStepFromServer({ stage: 'loaded', status: 'completed' })).toBe(6);
  });

  it('maps running validate to validate step even when stage is validated', () => {
    expect(shipmentWizardActiveStepFromServer({ stage: 'validated', status: 'running' })).toBe(5);
    expect(shipmentPipelineInFlight({ stage: 'validated', status: 'running' })).toBe(true);
    expect(shipmentJobHasValidationComplete({ stage: 'validated', status: 'running' })).toBe(false);
  });

  it('maps shipment_mapping_ready to column mapping step', () => {
    expect(shipmentWizardActiveStepFromServer({ stage: 'shipment_mapping_ready', status: 'completed' })).toBe(4);
  });

  it('maps validated idle to validate & resolve step', () => {
    expect(shipmentWizardActiveStepFromServer({ stage: 'validated', status: 'completed' })).toBe(5);
  });

  it('maps an apply that is still running to the apply step', () => {
    expect(
      shipmentWizardActiveStepFromServer({ stage: 'validated', status: 'running', importMode: 'apply' })
    ).toBe(6);
    expect(shipmentJobHasValidationComplete({ stage: 'validated', status: 'running', importMode: 'apply' })).toBe(
      false
    );
  });

  it('does not treat failure or cancel as validation success', () => {
    expect(shipmentJobHasValidationComplete({ stage: 'failed', status: 'failed' })).toBe(false);
    expect(
      shipmentJobHasValidationComplete({
        stage: 'failed',
        status: 'failed',
        errorSummary: 'Cancelled by user',
      })
    ).toBe(false);
    expect(shipmentWizardActiveStepFromServer({ stage: 'failed', status: 'failed' })).toBe(5);
  });
});

const resting: {
  attempt: 'validate' | 'apply' | null;
  attemptSnapshotReady: boolean;
  progressPhase: string | null;
  progressFromThisAttempt: boolean;
} = {
  attempt: null,
  attemptSnapshotReady: true,
  progressPhase: null,
  progressFromThisAttempt: false,
};

describe('shipment operator view', () => {
  it('reopens a finished validate on the resolve step without the write-evidence rail', () => {
    const view = shipmentOperatorView({
      ...resting,
      job: { stage: 'validated', status: 'completed', importMode: 'validate' },
      progressPhase: 'writing_shipment_lines',
      progressFromThisAttempt: true,
      needsReviewCount: 23,
    });
    expect(view.state).toBe('review_required');
    expect(view.wizardStep).toBe(5);
    expect(view.showValidateProgress).toBe(false);
    expect(view.visibleProgressPhase).toBeNull();
    expect(view.pollIntervalMs).toBe(false);
    expect(view.showSteward).toBe(true);
    expect(view.applyEnabled).toBe(true);
    expect(view.validationComplete).toBe(true);
    expect(shipmentOutcomeCopy(view.state, 23)?.title).toContain('Review required');
    expect(shipmentOutcomeCopy(view.state, 23)?.title).toContain('not a block');
  });

  it('ignores a stale write-evidence phase once the job row is terminal', () => {
    const view = shipmentOperatorView({
      ...resting,
      job: { stage: 'validated', status: 'completed', importMode: 'validate' },
      progressPhase: 'writing_shipment_lines',
      progressFromThisAttempt: true,
      needsReviewCount: null,
    });
    expect(view.state).toBe('validated');
    expect(view.showValidateProgress).toBe(false);
    expect(view.visibleProgressPhase).toBeNull();
    expect(view.pollIntervalMs).toBe(false);
    expect(shipmentOutcomeCopy(view.state, null)?.title).toContain('Checking which names');
    expect(shipmentOutcomeCopy(view.state, null)?.title).not.toContain('Ready to apply');
  });

  it('does not treat the previous terminal row as completion of a new attempt', () => {
    const view = shipmentOperatorView({
      job: { stage: 'validated', status: 'completed', importMode: 'validate' },
      attempt: 'validate',
      attemptSnapshotReady: false,
      progressPhase: 'complete',
      progressFromThisAttempt: true,
      needsReviewCount: 0,
    });
    expect(view.state).toBe('validating');
    expect(view.validationComplete).toBe(false);
    expect(view.showValidateProgress).toBe(true);
    expect(view.visibleProgressPhase).toBeNull();
    expect(view.pollIntervalMs).toBe(1500);
    expect(view.applyEnabled).toBe(false);
  });

  it('keeps polling when the fresh snapshot is still mapping-ready', () => {
    const view = shipmentOperatorView({
      job: { stage: 'shipment_mapping_ready', status: 'completed', importMode: 'validate' },
      attempt: 'validate',
      attemptSnapshotReady: true,
      progressPhase: 'writing_shipment_lines',
      progressFromThisAttempt: false,
      needsReviewCount: null,
    });
    expect(view.state).toBe('validating');
    expect(view.visibleProgressPhase).toBeNull();
    expect(view.pollIntervalMs).toBe(1500);
    expect(view.wizardStep).toBe(5);
  });

  it('stays on mapping and does not poll before dispatch', () => {
    const view = shipmentOperatorView({
      ...resting,
      job: { stage: 'shipment_mapping_ready', status: 'completed', importMode: 'validate' },
      progressPhase: 'writing_shipment_lines',
      progressFromThisAttempt: true,
      needsReviewCount: 0,
    });
    expect(view.state).toBe('mapping');
    expect(view.wizardStep).toBe(4);
    expect(view.showValidateProgress).toBe(false);
    expect(view.pollIntervalMs).toBe(false);
  });

  it('does not finish a running validate from a late complete phase or a full bar', () => {
    const view = shipmentOperatorView({
      job: { stage: 'validated', status: 'running', importMode: 'validate' },
      attempt: 'validate',
      attemptSnapshotReady: true,
      progressPhase: 'complete',
      progressFromThisAttempt: true,
      needsReviewCount: 0,
    });
    expect(view.state).toBe('validating');
    expect(view.visibleProgressPhase).toBeNull();
    expect(view.validationComplete).toBe(false);
    expect(view.pollIntervalMs).toBe(1500);

    const writing = shipmentOperatorView({
      job: { stage: 'validated', status: 'running', importMode: 'validate' },
      attempt: 'validate',
      attemptSnapshotReady: true,
      progressPhase: 'writing_shipment_lines',
      progressFromThisAttempt: true,
      needsReviewCount: 0,
    });
    expect(writing.state).toBe('validating');
    expect(writing.visibleProgressPhase).toBe('writing_shipment_lines');
    expect(writing.showValidateProgress).toBe(true);
  });

  it('shows apply in flight on step 6 and hides the validate rail', () => {
    const view = shipmentOperatorView({
      job: { stage: 'validated', status: 'running', importMode: 'apply' },
      attempt: 'apply',
      attemptSnapshotReady: true,
      progressPhase: 'writing_shipment_lines',
      progressFromThisAttempt: true,
      needsReviewCount: 23,
    });
    expect(view.state).toBe('applying');
    expect(view.wizardStep).toBe(6);
    expect(view.showValidateProgress).toBe(false);
    expect(view.visibleProgressPhase).toBeNull();
    expect(view.applyEnabled).toBe(false);
    expect(view.pollIntervalMs).toBe(1500);
  });

  it('does not call a validated job applied', () => {
    const view = shipmentOperatorView({
      ...resting,
      job: { stage: 'validated', status: 'completed', importMode: 'validate' },
      needsReviewCount: 0,
    });
    expect(view.state).toBe('ready_to_apply');
    expect(view.wizardStep).toBe(5);
    expect(shipmentOperatorView({
      ...resting,
      job: { stage: 'loaded', status: 'completed', importMode: 'apply' },
      needsReviewCount: 23,
    }).state).toBe('applied');
  });

  it('separates review required from ready without blocking apply', () => {
    const review = shipmentOperatorView({
      ...resting,
      job: { stage: 'validated', status: 'completed' },
      needsReviewCount: 23,
    });
    const ready = shipmentOperatorView({
      ...resting,
      job: { stage: 'validated', status: 'completed' },
      needsReviewCount: 0,
    });
    const unknown = shipmentOperatorView({
      ...resting,
      job: { stage: 'validated', status: 'completed' },
      needsReviewCount: null,
    });
    expect(review.state).toBe('review_required');
    expect(review.applyEnabled).toBe(true);
    expect(ready.state).toBe('ready_to_apply');
    expect(unknown.state).toBe('validated');
    expect(unknown.applyEnabled).toBe(true);
  });

  it('separates failure, cancel, and completed with errors', () => {
    const failed = shipmentOperatorView({
      ...resting,
      job: { stage: 'failed', status: 'failed', errorSummary: 'Worker raised' },
      needsReviewCount: 0,
    });
    const cancelled = shipmentOperatorView({
      ...resting,
      job: { stage: 'failed', status: 'failed', errorSummary: 'Cancelled by user' },
      needsReviewCount: 0,
    });
    const withErrors = shipmentOperatorView({
      ...resting,
      job: { stage: 'validated', status: 'completed_with_errors' },
      needsReviewCount: 2,
    });
    expect(failed.state).toBe('failed');
    expect(failed.showSteward).toBe(false);
    expect(failed.validationComplete).toBe(false);
    expect(cancelled.state).toBe('cancelled');
    expect(cancelled.validationComplete).toBe(false);
    expect(withErrors.state).toBe('completed_with_errors');
    expect(withErrors.showSteward).toBe(true);
    expect(withErrors.applyEnabled).toBe(true);
    expect(withErrors.showValidateProgress).toBe(false);
    expect(shipmentOutcomeCopy('failed', 0)?.severity).toBe('error');
    expect(shipmentOutcomeCopy('cancelled', 0)?.title).toContain('Cancelled');
  });

  it('stops the attempt poll on a terminal snapshot and keeps it while the snapshot is stale', () => {
    const terminal = { stage: 'validated', status: 'completed', importMode: 'validate' };
    expect(shipmentAttemptPollIntervalMs(terminal, 'validate', true)).toBe(false);
    expect(shipmentAttemptPollIntervalMs(terminal, 'validate', false)).toBe(1500);
    expect(shipmentAttemptPollIntervalMs(null, 'validate', false)).toBe(1500);
    expect(shipmentAttemptPollIntervalMs({ stage: 'validated', status: 'running', importMode: 'apply' }, 'apply', true)).toBe(
      1500
    );
    expect(shipmentAttemptPollIntervalMs({ stage: 'loaded', status: 'completed', importMode: 'apply' }, 'apply', true)).toBe(
      false
    );
  });
});

describe('shipment job focus, deep link, and back', () => {
  it('follows the URL job when it differs from the session upload', () => {
    expect(
      shipmentFocusedJobId({
        urlJobId: 1718,
        lastJobId: 99,
        sessionUploadJobId: 99,
        urlJobIdWhenUploadFinished: null,
      })
    ).toBe(1718);
  });

  it('keeps a just-uploaded job while the URL is still the one that was open', () => {
    expect(
      shipmentFocusedJobId({
        urlJobId: 1718,
        lastJobId: 1800,
        sessionUploadJobId: 1800,
        urlJobIdWhenUploadFinished: 1718,
      })
    ).toBe(1800);
    expect(
      shipmentFocusedJobId({
        urlJobId: null,
        lastJobId: 1800,
        sessionUploadJobId: 1800,
        urlJobIdWhenUploadFinished: null,
      })
    ).toBe(1800);
  });

  it('reads job, then job_id, then jobId', () => {
    expect(readImportJobIdParam(new URLSearchParams('job=1718&job_id=1&jobId=2'))).toBe(1718);
    expect(readImportJobIdParam(new URLSearchParams('job_id=1718'))).toBe(1718);
    expect(readImportJobIdParam(new URLSearchParams('jobId=1718'))).toBe(1718);
    expect(readImportJobIdParam(new URLSearchParams('job=abc&job_id=1718'))).toBeNull();
    expect(readImportJobIdParam(new URLSearchParams(''))).toBeNull();
  });

  it('opens a task-menu shipment link on the same job param the page reads', () => {
    const href = backgroundTaskHref({ template_slug: 'inbound_shipments', import_job_id: 1718 });
    expect(href).toBe('/admin/imports?job=1718');
    const params = new URLSearchParams(href.split('?')[1]);
    expect(readImportJobIdParam(params)).toBe(1718);
    expect(backgroundTaskHref({ template_slug: 'distributor_inventory', import_job_id: 12 })).toBe(
      '/admin/mappings?import_job_id=12'
    );
    expect(backgroundTaskHref({ template_slug: 'customer_sell_through', import_job_id: 4 })).toBe(
      '/admin/imports?job=4'
    );
  });

  it('keeps Back on the user step until the server step changes', () => {
    const opened = shipmentStepAfterServerDerivation({
      remembered: { jobId: null, step: null },
      jobId: 1718,
      derived: 5,
      userStep: 0,
      holdBelowValidate: false,
    });
    expect(opened.applyStep).toBe(5);
    const back = shipmentStepAfterServerDerivation({
      remembered: opened.remembered,
      jobId: 1718,
      derived: 5,
      userStep: 4,
      holdBelowValidate: false,
    });
    expect(back.applyStep).toBeNull();
    const held = shipmentStepAfterServerDerivation({
      remembered: opened.remembered,
      jobId: 1718,
      derived: 4,
      userStep: 5,
      holdBelowValidate: true,
    });
    expect(held.applyStep).toBeNull();
    const advanced = shipmentStepAfterServerDerivation({
      remembered: opened.remembered,
      jobId: 1718,
      derived: 6,
      userStep: 5,
      holdBelowValidate: true,
    });
    expect(advanced.applyStep).toBe(6);
  });

  it('sums needs-review counts and treats a missing payload as unknown', () => {
    expect(sumShipmentNeedsReview(undefined)).toBeNull();
    expect(sumShipmentNeedsReview({ distributor: { needs_review: 0 }, customer: { needs_review: 23 } })).toBe(23);
    expect(sumShipmentNeedsReview({ distributor: { needs_review: 0 }, customer: { needs_review: 0 } })).toBe(0);
  });
});

describe('filterShipmentStewardCandidates', () => {
  const plan = new Map<number, Record<string, unknown>>();

  it('keeps shipment_distributor rows when distributor tab filter is active', () => {
    const rows = [
      {
        id: 1,
        entity_type: 'shipment_distributor',
        status: 'needs_review',
        match_reason: null,
        context: { party: 'bill_to' },
        suggested_action: null,
      },
    ];
    const filtered = filterShipmentStewardCandidates(rows, { ...defaultFilters(), entity: 'distributor' }, plan);
    expect(filtered).toHaveLength(1);
  });

  it('filters out customer rows on distributor tab', () => {
    const rows = [
      {
        id: 2,
        entity_type: 'shipment_customer_token',
        status: 'needs_review',
        match_reason: null,
        context: {},
        suggested_action: null,
      },
    ];
    const filtered = filterShipmentStewardCandidates(rows, { ...defaultFilters(), entity: 'distributor' }, plan);
    expect(filtered).toHaveLength(0);
  });
});

describe('shipment job precedence', () => {
  const validated = { id: 8, stage: 'validated' };
  const loaded = { id: 8, stage: 'loaded' };
  const mapping = { id: 9, stage: 'shipment_mapping_ready' };

  it('uses the focused job when no attempt is in flight', () => {
    expect(
      shipmentAuthoritativeJob({
        applyAsync: false,
        validateAsync: false,
        freshApply: loaded,
        freshValidate: validated,
        focusedJob: mapping,
      })
    ).toBe(mapping);
  });

  it('uses only the fresh snapshot for the attempt that is running', () => {
    expect(
      shipmentAuthoritativeJob({
        applyAsync: false,
        validateAsync: true,
        freshApply: loaded,
        freshValidate: null,
        focusedJob: mapping,
      })
    ).toBeNull();
    expect(
      shipmentAuthoritativeJob({
        applyAsync: true,
        validateAsync: false,
        freshApply: loaded,
        freshValidate: validated,
        focusedJob: mapping,
      })
    ).toBe(loaded);
  });

  it('rejects an attempt snapshot recorded before this attempt started', () => {
    expect(shipmentAttemptSnapshotCurrent({ id: 8 }, 8, 100, 200)).toBe(false);
    expect(shipmentAttemptSnapshotCurrent({ id: 8 }, 8, 200, 200)).toBe(true);
    expect(shipmentAttemptSnapshotCurrent({ id: 7 }, 8, 300, 200)).toBe(false);
    expect(shipmentAttemptSnapshotCurrent({ id: 8 }, 8, 50, 0)).toBe(true);
  });

  it('does not arm polling when a late response belongs to another job', () => {
    expect(shipmentAttemptMayArmPolling(801, 801)).toBe(true);
    expect(shipmentAttemptMayArmPolling(802, 801)).toBe(false);
    expect(shipmentAttemptMayArmPolling(null, 801)).toBe(false);
  });
});

function defaultFilters() {
  return {
    queue: 'all' as const,
    entity: 'all' as const,
    party: 'all' as const,
    verifyNameOnly: false,
    specialCategoryOnly: false,
    duplicateUnresolvedOnly: false,
  };
}
