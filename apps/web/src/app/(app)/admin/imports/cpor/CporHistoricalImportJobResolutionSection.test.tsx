import { describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactElement } from 'react';

import { apiPost } from '@/lib/api';
import { stewardWriteAccess, useStewardWriteAccess } from '@/features/shell/stewardAccess';
import { CporCandidateStewardDrawer } from './CporCandidateStewardDrawer';
import { CporProvisionalCustomerAction } from './CporProvisionalCustomerAction';
import { fetchCporHistoricalCandidates, fetchCporHistoricalSummary } from './cporHistoricalImportApi';
import { CporHistoricalImportJobResolutionSection } from './CporHistoricalImportJobResolutionSection';
import type { CporHistoricalCandidate, CporPlanClass } from './cporHistoricalSteward.config';
import { CPOR_HISTORICAL_ENGINE_CONFIG } from './cporHistoricalSteward.engineConfig';

const PRODUCT_CANDIDATES: CporHistoricalCandidate[] = [
  {
    id: 101,
    entity: 'product',
    token: 'MODEL-A',
    row_count: 4,
    status: 'unresolved',
    confidence: 1,
    plan_class: 'ready_to_map',
    match_reason: 'exact_key',
    suggestions: [{ dim_id: 11, label: 'Model A Pro', score: 1, reason: 'exact_key' }],
    sample_raw_values: ['MODEL-A', 'Model A'],
    case_codes: ['CASE-1'],
    total_units: 12,
    total_reported_value: 3400,
  },
  {
    id: 102,
    entity: 'product',
    token: 'MODEL-B',
    row_count: 1,
    status: 'unresolved',
    confidence: 1.0,
    plan_class: 'ambiguous_eligible',
    match_reason: 'exact_key_collision:sales_model_name',
    suggestions: [
      { dim_id: 21, label: 'Model B One', score: 1.0, reason: 'exact_key_collision:sales_model_name' },
      { dim_id: 22, label: 'Model B Two', score: 1.0, reason: 'exact_key_collision:sales_model_name' },
    ],
    sample_raw_values: ['MODEL-B'],
    case_codes: ['CASE-2'],
    total_units: 3,
    total_reported_value: null,
  },
];

const PLAN = {
  import_job_id: 42,
  summary: { total: 3, ready: 2, not_ready: 1 },
  rows: [
    { candidate_id: 101, ready: true, entity: 'product', token: 'MODEL-A',
      suggested_target_id: 11, suggested_target_label: 'Model A Pro', row_count: 4, reason: 'exact_key' },
    { candidate_id: 102, ready: false, entity: 'product', token: 'MODEL-B' },
    { candidate_id: 201, ready: true, entity: 'customer', token: 'Retail',
      suggested_target_id: 54, suggested_target_label: 'Retail South', row_count: 2, reason: 'exact_key' },
  ],
};

vi.mock('./cporHistoricalImportApi', async () => {
  const actual = await vi.importActual<typeof import('./cporHistoricalImportApi')>(
    './cporHistoricalImportApi'
  );
  return {
    ...actual,
    fetchCporHistoricalSummary: vi.fn(async () => ({
      id: 42,
      stage: 'validated',
      status: 'completed',
      file_name: 'test.xlsx',
      staging_count: 10,
      unresolved_counts: { product: 2, customer: 1, distributor: 0 },
      plan_class_counts: {
        customer: { ready_to_map: 1 },
        product: {
          ready_to_map: 1,
          ambiguous_eligible: 1,
          no_match: 0,
          needs_review: 0,
        },
      },
      cases_ready: 3,
      cases_blocked: 1,
      plan: PLAN,
      revision: 'r1',
    })),
    fetchCporHistoricalCandidates: vi.fn(
      async (
        _jobId: number,
        _entity: string,
        opts: { skip: number; limit: number; planClass?: CporPlanClass | null }
      ) => {
        const filtered = opts.planClass
          ? PRODUCT_CANDIDATES.filter((c) => c.plan_class === opts.planClass)
          : PRODUCT_CANDIDATES;
        return {
          entity: 'product',
          candidates: filtered,
          items: filtered,
          total: filtered.length,
          skip: opts.skip,
          limit: opts.limit,
          counts: { product: 2, customer: 1, distributor: 0 },
          plan_class_counts: {
            product: {
              ready_to_map: 1,
              ambiguous_eligible: 1,
              no_match: 0,
              needs_review: 0,
            },
          },
        };
      }
    ),
  };
});

vi.mock('@/features/shell/stewardAccess', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/features/shell/stewardAccess')>()),
  useStewardWriteAccess: vi.fn(),
}));

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  apiPost: vi.fn(async () => ({ task_id: 'apply' })),
}));

vi.mock('@/features/background-tasks/backgroundTaskRegistry', () => ({
  registerClientBackgroundTask: vi.fn(),
  finishClientBackgroundTask: vi.fn(),
}));

vi.mock('./cporResolutionPlanTaskPoll', () => ({
  pollCporResolutionPlanTask: vi.fn(async () => ({ applied: 1, skipped_not_ready: 1, results: [
    { candidate_id: 101, status: 'applied' },
    { candidate_id: 201, status: 'skipped_not_ready', detail: 'target_changed' },
  ] })),
}));

function wrap(ui: ReactElement) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

describe('CporHistoricalImportJobResolutionSection', () => {
  it('reuses the complete summary across tabs and maps only individually confirmed names', async () => {
    const user = userEvent.setup();
    vi.clearAllMocks();
    vi.mocked(useStewardWriteAccess).mockReturnValue(stewardWriteAccess('steward'));
    const customers = ['IC', 'ABC', 'Other'].map((token, i) => ({
      id: i + 301, entity: 'customer', token, status: 'unresolved', row_count: i + 2,
      confidence: 0.95, confidence_band: 'low' as const, plan_class: 'needs_review',
      suggestions: [{ dim_id: i + 90, label: 'Master ' + i, reason: 'prefix_match', score: 0.95 }],
    }));
    vi.mocked(fetchCporHistoricalSummary).mockResolvedValueOnce({
      id: 42, stage: 'validated', status: 'completed', file_name: 'test.xlsx',
      staging_count: 12, cases_ready: 0, cases_blocked: 2,
      unresolved_counts: { product: 2, customer: 3, distributor: 0 },
      candidate_snapshot: { product: PRODUCT_CANDIDATES, customer: customers, distributor: [] },
    });
    wrap(<CporHistoricalImportJobResolutionSection importJobId={42} />);
    expect(await screen.findByText('Model A Pro')).toBeInTheDocument();
    expect(screen.getAllByTestId('cpor-historical-confidence-band')).toHaveLength(1);
    await user.click(screen.getByTestId('cpor-historical-tab-customer'));
    expect(await screen.findByText('Master 0')).toBeInTheDocument();
    expect(screen.getAllByTestId('cpor-historical-confidence-band').map((chip) => chip.textContent))
      .toEqual(['Low', 'Low', 'Low']);
    expect(screen.queryByText('0.95')).not.toBeInTheDocument();
    expect(fetchCporHistoricalCandidates).not.toHaveBeenCalled();
    await user.click(screen.getByText('Review suggestions (3)'));
    expect(screen.getByText('Map confirmed (0)')).toBeDisabled();
    await user.click(screen.getByLabelText('Confirm IC to Master 0'));
    await user.click(screen.getByLabelText('Confirm ABC to Master 1'));
    const memory = screen.getByLabelText(/Remember confirmed customers/);
    expect(memory).not.toBeChecked();
    await user.click(memory);
    await user.click(screen.getByText('Map confirmed (2)'));
    await waitFor(() => expect(apiPost).toHaveBeenCalledWith(
      '/api/v1/cpor/historical-import/jobs/42/bulk-map-token',
      { entity: 'customer', confirm: true, remember_customer: true, reviewed: [
        { token: 'IC', dim_id: 90, row_count: 2 },
        { token: 'ABC', dim_id: 91, row_count: 3 },
      ] }
    ));
  }, 15000);

  it('shows case holds and reviews a prior product through the guarded map route', async () => {
    const user = userEvent.setup();
    vi.clearAllMocks();
    vi.mocked(fetchCporHistoricalSummary).mockResolvedValueOnce({
      id: 42, stage: 'validated', status: 'completed', file_name: 'test.xlsx',
      staging_count: 12, cases_ready: 0, cases_blocked: 1, unresolved_counts: {},
      case_blockers: { previous_product_mapping: ['CASE1'], duplicate_line_grain: ['CASE2'] },
      held_notes: { CASE2: ['M1: rows 3 and 4 differ in cost.'] },
      review_notes: { CASE3: ['The rows give different exchange rates.'] },
      previous_products: [{ id: 801, product_id: 34, token: 'MA', label: 'Old choice',
        case_codes: ['CASE1'], row_count: 3 }],
    });
    wrap(<CporHistoricalImportJobResolutionSection importJobId={42} />);
    expect(await screen.findByText('CASE2: M1: rows 3 and 4 differ in cost.')).toBeInTheDocument();
    expect(screen.getByText('rows for the same line have different figures (1)')).toBeInTheDocument();
    expect(screen.getByText('CASE3: The rows give different exchange rates.')).toBeInTheDocument();
    await user.click(await screen.findByText('Review MA (3 rows)'));
    expect(await screen.findByText('Old choice')).toBeInTheDocument();
    await user.click(screen.getByTestId('cpor-historical-suggestion-map-34'));
    await waitFor(() => expect(apiPost).toHaveBeenCalledWith(
      '/api/v1/cpor/historical-import/jobs/42/map-token',
      { entity: 'product', token: 'MA', dim_id: 34, previous_product: { product_id: 34, row_count: 3 } },
    ));
  });

  it('renders entity tabs when jobId is set', async () => {
    wrap(<CporHistoricalImportJobResolutionSection importJobId={42} />);
    expect(await screen.findByTestId('cpor-historical-entity-tabs')).toBeInTheDocument();
    expect(screen.getByTestId('cpor-historical-tab-product')).toBeInTheDocument();
    expect(screen.getByTestId('cpor-historical-tab-customer')).toBeInTheDocument();
    expect(screen.getByTestId('cpor-historical-tab-distributor')).toBeInTheDocument();
    expect(screen.getByTestId('cpor-historical-steward-workspace-viewport-shell')).toBeInTheDocument();
    expect(screen.getByTestId('dsi-steward-candidate-filters')).toBeInTheDocument();
  });

  it('shows confidence bands, units/value, and plan toolbar from Unit C payload', async () => {
    wrap(<CporHistoricalImportJobResolutionSection importJobId={42} />);
    expect(await screen.findByText('Model A Pro')).toBeInTheDocument();
    expect(screen.getAllByTestId('cpor-historical-confidence-band').length).toBeGreaterThan(0);
    expect(screen.getByText('12')).toBeInTheDocument();
    expect(screen.getByText('3400')).toBeInTheDocument();
    expect(screen.getByTestId('cpor-resolution-plan-toolbar')).toBeInTheDocument();
    expect(screen.getByTestId('cpor-resolution-plan-apply-all')).toBeInTheDocument();
    expect(screen.getByTestId('dsi-candidates-pagination')).toBeInTheDocument();
    expect(screen.getByTestId('dsi-filter-queue-ambiguous_eligible')).toBeInTheDocument();
    expect(screen.queryByTestId('dsi-filter-queue-provisional')).not.toBeInTheDocument();
  });

  it('opens suggestion-first drawer (not autocomplete-only)', async () => {
    const user = userEvent.setup();
    wrap(<CporHistoricalImportJobResolutionSection importJobId={42} />);
    await screen.findByText('Model A Pro');
    const mapButtons = await screen.findAllByRole('button', { name: 'Map…' });
    await user.click(mapButtons[0]!);
    expect(await screen.findByTestId('cpor-historical-drawer-intelligence')).toBeInTheDocument();
    expect(screen.getByTestId('cpor-historical-suggestion').compareDocumentPosition(
      screen.getByTestId('cpor-historical-drawer-evidence')
    ) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getByTestId('cpor-historical-suggestion')).toBeInTheDocument();
    expect(screen.getByTestId('cpor-historical-suggestion-map-11')).toBeInTheDocument();
    expect(screen.getByTestId('cpor-historical-drawer-override-search')).toBeInTheDocument();
  });

  it('filters by plan_class ready_to_map via server plan_class param', async () => {
    const user = userEvent.setup();
    wrap(<CporHistoricalImportJobResolutionSection importJobId={42} />);
    await screen.findByText('MODEL-A');
    expect(screen.getByText('MODEL-B')).toBeInTheDocument();
    await user.click(screen.getByTestId('dsi-filter-queue-ready_to_map'));
    expect(await screen.findByText('MODEL-A')).toBeInTheDocument();
    expect(screen.queryByText('MODEL-B')).not.toBeInTheDocument();
  });

  it('uses persisted surrogate ids for row map test ids (not string-hash)', async () => {
    wrap(<CporHistoricalImportJobResolutionSection importJobId={42} />);
    expect(await screen.findByTestId('cpor-historical-row-map-101')).toBeInTheDocument();
    expect(screen.getByTestId('cpor-historical-row-map-102')).toBeInTheDocument();
  });

  it('refreshes job-wide counts and candidates even when the visible queue is empty', async () => {
    const user = userEvent.setup();
    vi.clearAllMocks();
    wrap(<CporHistoricalImportJobResolutionSection importJobId={42} />);
    await screen.findByText('MODEL-A');
    await waitFor(() => expect(screen.getByTestId('cpor-resolution-plan-refresh')).toBeEnabled());
    expect(screen.getByTestId('cpor-historical-tab-ready-product')).toHaveTextContent('1 ready');
    expect(screen.getByTestId('cpor-historical-tab-needs-work-product')).toHaveTextContent('1 needs work');
    expect(screen.getByTestId('cpor-historical-tab-ready-customer')).toHaveTextContent('1 ready');
    expect(screen.queryByTestId('cpor-historical-tab-needs-work-customer')).not.toBeInTheDocument();
    await user.click(screen.getByTestId('dsi-filter-queue-no_match'));
    await waitFor(() => expect(screen.queryByText('MODEL-A')).not.toBeInTheDocument());
    await waitFor(() => expect(screen.getByTestId('cpor-resolution-plan-refresh')).toBeEnabled());
    vi.clearAllMocks();
    await user.click(screen.getByTestId('cpor-resolution-plan-refresh'));
    await waitFor(() => expect(fetchCporHistoricalSummary).toHaveBeenCalledTimes(1));
    // The page of the new list, from that same result. No plan is computed next to it.
    await waitFor(() => expect(fetchCporHistoricalCandidates).toHaveBeenCalledTimes(1));
    expect(vi.mocked(fetchCporHistoricalCandidates).mock.calls[0]![2]).toMatchObject({ revision: 'r1' });
    expect(apiPost).not.toHaveBeenCalled();
  });

  it('disables stale targets during recompute and rereads off-page tab counts', async () => {
    const user = userEvent.setup();
    wrap(<CporHistoricalImportJobResolutionSection importJobId={42} />);
    const apply = screen.getByTestId('cpor-resolution-plan-apply-all');
    await waitFor(() => expect(apply).toBeEnabled());
    let finish!: () => void;
    vi.mocked(fetchCporHistoricalSummary).mockReturnValueOnce(new Promise((resolve) => {
      finish = () => resolve({
      id: 42, stage: 'validated', status: 'completed', file_name: 'test.xlsx',
      staging_count: 10, cases_ready: 2, cases_blocked: 2,
      unresolved_counts: { product: 2, customer: 2, distributor: 0 },
      plan_class_counts: {
        product: { ready_to_map: 1, ambiguous_eligible: 1 },
        customer: { ready_to_map: 1, needs_review: 1 },
      },
      plan: PLAN, revision: 'r2',
      });
    }));
    await user.click(screen.getByTestId('cpor-resolution-plan-refresh'));
    expect(await screen.findByTestId('cpor-resolution-plan-refreshing')).toBeInTheDocument();
    expect(apply).toBeDisabled();
    finish();
    expect(await screen.findByTestId('cpor-historical-tab-needs-work-customer')).toHaveTextContent('1 needs work');
    expect(screen.getByTestId('cpor-historical-tab-count-customer')).toHaveTextContent('(2)');
    await waitFor(() => expect(apply).toBeEnabled());
  });

  it('previews every ready target across tabs and pins exactly those IDs when confirmed', async () => {
    const user = userEvent.setup();
    vi.clearAllMocks();
    // MODEL-B is shared: its high rows are ready on their own, next to the open name.
    vi.mocked(fetchCporHistoricalSummary).mockResolvedValueOnce({
      id: 42, stage: 'validated', status: 'completed', file_name: 'test.xlsx', staging_count: 10,
      cases_ready: 2, cases_blocked: 2, unresolved_counts: { product: 2, customer: 1, distributor: 0 }, revision: 'r7',
      plan: { import_job_id: 42, summary: { total: 3, ready: 3, not_ready: 1 },
      rows: [
        { candidate_id: 101, ready: true, entity: 'product', token: 'MODEL-A',
          suggested_target_id: 11, suggested_target_label: 'Model A Pro', row_count: 4, reason: 'exact_key' },
        { candidate_id: 102, ready: false, entity: 'product', token: 'MODEL-B', row_count: 9 },
        { candidate_id: -10221, parent_candidate_id: 102, ready: true, entity: 'product', token: 'MODEL-B',
          suggested_target_id: 21, suggested_target_label: 'Model B One', row_count: 6, case_codes: ['C1', 'C2'],
          from: '2025-10-06', to: '2025-11-02', reason: '412 units sold here Oct to Nov 2025; the other version 3.' },
        { candidate_id: 201, ready: true, entity: 'customer', token: 'Retail',
          suggested_target_id: 54, suggested_target_label: 'Retail South', row_count: 2, reason: 'exact_key' },
      ] },
    });
    wrap(<CporHistoricalImportJobResolutionSection importJobId={42} />);
    await waitFor(() => expect(screen.getByTestId('cpor-resolution-plan-apply-all')).toBeEnabled());
    await user.click(screen.getByTestId('cpor-resolution-plan-apply-all'));
    const dialog = within(await screen.findByRole('dialog'));
    expect(dialog.getByText('Model A Pro')).toBeInTheDocument();
    expect(dialog.getByText('Retail South')).toBeInTheDocument();
    expect(dialog.getByText('Model B One')).toBeInTheDocument();
    expect(dialog.getByText(/6 rows · 2 cases · 6 Oct 2025 to 2 Nov 2025 .* 412 units sold here/)).toBeInTheDocument();
    expect(apiPost).not.toHaveBeenCalled();
    await user.click(dialog.getByTestId('cpor-resolution-plan-apply-all-confirm'));
    await waitFor(() => expect(apiPost).toHaveBeenCalledWith(
      CPOR_HISTORICAL_ENGINE_CONFIG.applyPlanAsyncPath(42),
      { candidate_ids: [101, -10221, 201], expected_targets: { 101: 11, [-10221]: 21, 201: 54 },
        expected_rows: { [-10221]: 6 }, revision: 'r7' },
    ));
    expect(await screen.findByText(/#201 target changed/)).toBeInTheDocument();
    expect(apiPost).toHaveBeenCalledTimes(1);
  });

  it('previews just selected ready rows and cancel does not apply them', async () => {
    const user = userEvent.setup();
    vi.clearAllMocks();
    wrap(<CporHistoricalImportJobResolutionSection importJobId={42} />);
    await waitFor(() => expect(screen.getByTestId('cpor-plan-select-visible-ready')).toBeEnabled());
    await user.click(screen.getByTestId('cpor-plan-select-visible-ready'));
    await user.click(screen.getByTestId('cpor-resolution-plan-apply-selected'));
    const dialog = within(await screen.findByRole('dialog'));
    expect(dialog.getByText('Model A Pro')).toBeInTheDocument();
    expect(dialog.queryByText('Retail South')).not.toBeInTheDocument();
    await user.click(dialog.getByText('Cancel'));
    expect(apiPost).not.toHaveBeenCalled();
  });

  it('shows prompt when jobId is null', () => {
    wrap(<CporHistoricalImportJobResolutionSection importJobId={null} />);
    expect(screen.getByTestId('cpor-historical-import-job-resolution-section')).toHaveTextContent(
      /Upload and validate/
    );
  });
});

describe('CPOR provisional customer access', () => {
  it('only remembers customer mappings when explicitly requested', async () => {
    const user = userEvent.setup();
    vi.mocked(useStewardWriteAccess).mockReturnValue(stewardWriteAccess('steward'));
    const onMap = vi.fn(async () => {});
    wrap(<CporCandidateStewardDrawer
      entity="customer"
      candidate={{
        id: 10, token: 'Partner', row_count: 1, status: 'unresolved', entity_type: 'customer',
        normalized_key: 'PARTNER', total_units: null, total_reported_value: null, sample_raw_values: null,
        match_reason: 'prefix_match', confidence_score: 0.92, context: null,
        suggestions: [{ dim_id: 24, label: 'Partner A', score: 0.92, reason: 'prefix_match' }],
      }}
      onClose={vi.fn()} onMap={onMap}
    />);
    const remember = screen.getByRole('checkbox', { name: /remember it for future imports/i });
    expect(remember).not.toBeChecked();
    await user.click(remember);
    await user.click(screen.getByTestId('cpor-historical-suggestion-map-24'));
    expect(onMap).toHaveBeenCalledWith({ token: 'Partner', dimId: 24, rememberCustomer: true });
  });

  it('hides master creation from planners', () => {
    vi.mocked(useStewardWriteAccess).mockReturnValue(stewardWriteAccess('planner'));
    wrap(<CporProvisionalCustomerAction importJobId={42} tokens={['Retail']} disabled={false} onSave={vi.fn()} />);
    expect(screen.queryByRole('button', { name: 'Add provisional customer' })).not.toBeInTheDocument();
  });

  it('requires explicit steward confirmation and submits the previewed names only once', async () => {
    const user = userEvent.setup();
    vi.clearAllMocks();
    vi.mocked(useStewardWriteAccess).mockReturnValue(stewardWriteAccess('steward'));
    const onSave = vi.fn((_names: string[], save: () => Promise<unknown>) => { void save(); });
    wrap(<CporProvisionalCustomerAction
      importJobId={42} tokens={['Store A', 'Store B', 'Store A']} disabled={false} onSave={onSave}
    />);
    await user.click(screen.getByRole('button', { name: 'Add 2 provisional customers' }));
    const preview = within(await screen.findByRole('dialog'));
    expect(preview.getByText('Store A')).toBeInTheDocument();
    expect(preview.getByText('Store B')).toBeInTheDocument();
    expect(apiPost).not.toHaveBeenCalled();
    await user.click(preview.getByRole('button', { name: 'Create and map' }));
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
    expect(onSave.mock.calls[0]![0]).toEqual(['Store A', 'Store B']);
    expect(apiPost).toHaveBeenCalledTimes(1);
    expect(apiPost).toHaveBeenCalledWith('/api/v1/cpor/historical-import/jobs/42/provisional-customers', {
      tokens: ['Store A', 'Store B'], confirm: true,
    });
  });
});

describe('CPOR_HISTORICAL_ENGINE_CONFIG', () => {
  it('points plan compute/apply at CPOR resolution-plan routes (not case-apply)', () => {
    expect(CPOR_HISTORICAL_ENGINE_CONFIG.computePlanAsyncPath(7)).toBe(
      '/api/v1/cpor/historical-import/jobs/7/resolution-plan/compute-async'
    );
    expect(CPOR_HISTORICAL_ENGINE_CONFIG.applyPlanAsyncPath(7)).toBe(
      '/api/v1/cpor/historical-import/jobs/7/resolution-plan/apply-async'
    );
    expect(CPOR_HISTORICAL_ENGINE_CONFIG.computeBackgroundKind).toBe('cpor_resolution_plan');
    expect(CPOR_HISTORICAL_ENGINE_CONFIG.applyBackgroundKind).toBe('cpor_resolution_plan');
  });
});
