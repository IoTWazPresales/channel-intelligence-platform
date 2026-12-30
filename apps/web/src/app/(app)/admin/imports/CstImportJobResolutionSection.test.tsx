import { afterEach, describe, expect, it, vi, beforeEach } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactElement } from 'react';

import { CstImportJobResolutionSection } from './CstImportJobResolutionSection';
import type { CstMappingCandidate } from './cstImportSteward.config';

const PRODUCT_CANDIDATES: CstMappingCandidate[] = [
  {
    id: 201,
    import_job_id: 7,
    entity_type: 'cst_product_token',
    normalized_key: 'widget-x',
    row_count: 3,
    total_units: 15,
    status: 'needs_review',
    match_reason: 'item_code',
    confidence_score: 1,
    sample_raw_values: ['WIDGET-X'],
    suggestions: [{ dim_id: 11, label: 'Widget X Pro', score: 1, reason: 'item_code' }],
  },
  {
    id: 202,
    import_job_id: 7,
    entity_type: 'cst_product_token',
    normalized_key: '1234567890123',
    row_count: 12,
    status: 'needs_review',
    plan_class: 'no_match',
    context: {
      identifier_rows: [{
        identifiers: { barcode: '1234567890123', sales_model: 'Widget Travel Case', customer_code: '78910' },
      }],
    },
  },
];

vi.mock('@/features/import-steward/useStewardResolutionPlan', () => ({
  useStewardResolutionPlan: () => ({
    readyPlanCandidateIds: [],
    planTableRows: [],
    suggestionsQuery: { data: null, isLoading: false, isFetching: false, isError: false, error: null },
    applyResolutionPlan: { isPending: false, mutateAsync: vi.fn() },
    setApplyAllConfirmOpen: vi.fn(),
    applyAllConfirmOpen: false,
  }),
}));

vi.mock('@/lib/api', async () => {
  const actual = await vi.importActual<typeof import('@/lib/api')>('@/lib/api');
  return {
    ...actual,
    apiGet: vi.fn(),
    apiPost: vi.fn(),
  };
});

import { apiGet, apiPost } from '@/lib/api';

function renderWithClient(ui: ReactElement) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

describe('CstImportJobResolutionSection', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  beforeEach(() => {
    vi.mocked(apiGet).mockImplementation(async (path: string) => {
      if (path.includes('cst-mapping-state')) {
        return { job_id: 7, customer_id: 42, blocking_errors: [] };
      }
      if (path.includes('entity=location')) {
        return { items: [], total: 0, skip: 0, limit: 1 };
      }
      if (path.includes('status=open') && path.includes('entity=product')) {
        return { items: [], total: PRODUCT_CANDIDATES.length, skip: 0, limit: 1 };
      }
      if (path.includes('status=all') && path.includes('entity=product')) {
        return { items: [], total: PRODUCT_CANDIDATES.length, skip: 0, limit: 1 };
      }
      if (path.includes('cst-candidates')) {
        return { items: PRODUCT_CANDIDATES, total: PRODUCT_CANDIDATES.length, skip: 0, limit: 100 };
      }
      return {};
    });
  });

  it('renders entity tabs and opens drawer with suggestion cards', async () => {
    const user = userEvent.setup();
    renderWithClient(<CstImportJobResolutionSection importJobId={7} />);

    expect(await screen.findByTestId('cst-import-job-resolution-section')).toBeInTheDocument();
    expect(await screen.findByTestId('cst-resolution-plan-toolbar')).toBeInTheDocument();
    expect(await screen.findByTestId('cst-import-entity-tabs')).toBeInTheDocument();
    expect(await screen.findByText('widget-x')).toBeInTheDocument();

    await user.click(screen.getByTestId('cst-import-row-map-201'));

    expect(await screen.findByTestId('cst-import-candidate-steward-drawer')).toBeInTheDocument();
    expect(screen.getByTestId('cst-import-suggestion-cards')).toBeInTheDocument();
    expect(screen.getByTestId('cst-import-suggestion-cards-item-11')).toBeInTheDocument();
  });

  it('shows and searches the source identifiers for a product with no suggestion', async () => {
    renderWithClient(<CstImportJobResolutionSection importJobId={7} />);

    // Wait on the text: looking up a row by its name reads the style of every cell, so on a busy machine
    // the wait ran out after two or three looks.
    await screen.findByText('widget-x');
    const row = screen.getByRole('row', { name: /Widget Travel Case/ });
    expect(within(row).getByText('1234567890123')).toBeVisible();
    expect(within(row).getByText('78910')).toBeVisible();
    expect(within(row).getByText('No suggestion')).toBeVisible();
    expect(within(row).getByTestId('cst-import-confidence-empty')).toBeVisible();

    const search = screen.getByRole('textbox', { name: 'Search model, barcode or product code' });
    // The search starts 300 ms after the last change. Move the clock instead of waiting on it: on a busy
    // machine the real wait ran out before the list was drawn again.
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    fireEvent.change(search, { target: { value: 'Travel Case' } });
    expect(screen.getByText('widget-x')).toBeInTheDocument();
    await act(async () => {
      vi.advanceTimersByTime(300);
      vi.useRealTimers();
    });
    await waitFor(() => expect(screen.queryByText('widget-x')).not.toBeInTheDocument());
    expect(screen.getByRole('row', { name: /Widget Travel Case/ })).toBeVisible();
  });

  it('brings ignored codes back, one from its drawer or many at once', async () => {
    const user = userEvent.setup();
    const ignored: CstMappingCandidate[] = [301, 302].map((id) => ({
      id, import_job_id: 7, entity_type: 'cst_product_token', normalized_key: `old-${id}`, row_count: 2, status: 'ignored',
    }));
    const usual = vi.mocked(apiGet).getMockImplementation()!;
    vi.mocked(apiGet).mockImplementation(async (path: string, ...rest) =>
      path.includes('status=ignored') ? { items: ignored, total: 2, skip: 0, limit: 100 } : usual(path, ...rest));
    vi.mocked(apiPost).mockImplementation(async (_path: string, body?: unknown) => {
      const ids = (body as { candidate_ids?: number[] }).candidate_ids ?? [];
      return {
        import_job_id: 7, action: 'restore', applied: ids.length, failed: 0,
        results: ids.map((id) => ({ candidate_id: id, ok: true, normalized_key: `old-${id}` })),
        totals: { ok_count: ids.length, not_ok_count: 0 },
      };
    });
    renderWithClient(<CstImportJobResolutionSection importJobId={7} />);
    await screen.findByText('widget-x');
    expect(screen.queryByTestId('cst-bulk-restore-open')).not.toBeInTheDocument();
    await user.click(screen.getByTestId('dsi-filter-queue-ignored'));
    await screen.findByText('old-301');
    expect(screen.queryByTestId('cst-bulk-map-open')).not.toBeInTheDocument();

    await user.click(screen.getByTestId('cst-import-row-map-301'));
    await user.click(await screen.findByTestId('cst-import-restore'));
    await waitFor(() =>
      expect(apiPost).toHaveBeenCalledWith('/api/v1/imports/jobs/7/cst-candidates/301/restore', {}));
    expect(await screen.findByTestId('cst-import-action-msg')).toHaveTextContent('need a match again');

    await user.click(screen.getByTestId('cst-bulk-restore-open'));
    await user.click(screen.getByRole('button', { name: 'Select visible' }));
    await user.click(await screen.findByTestId('cst-bulk-preview-inline'));
    await waitFor(() => expect(apiPost).toHaveBeenCalledWith(
      '/api/v1/imports/jobs/7/cst-steward-bulk-preview', { action: 'restore', candidate_ids: [301, 302] }));
    await user.click(await screen.findByTestId('cst-bulk-apply'));
    await waitFor(() => expect(apiPost).toHaveBeenCalledWith(
      '/api/v1/imports/jobs/7/cst-steward-bulk-apply', { action: 'restore', candidate_ids: [301, 302] }));
  });

  it('reviews group customer names in the shared steward drawer', async () => {
    const user = userEvent.setup();
    const customer: CstMappingCandidate = {
      id: 203, import_job_id: 7, entity_type: 'cst_customer_token',
      normalized_key: 'hifi corp', row_count: 30, status: 'needs_review',
      sample_raw_values: ['HiFi Corp'],
      suggestions: [{ dim_id: 11, label: 'Hifi', score: 1, reason: 'exact_customer' }],
    };
    vi.mocked(apiGet).mockImplementation(async (path: string) => {
      if (path.includes('cst-mapping-state')) return { job_id: 7 };
      if (path.includes('entity=customer')) return { items: [customer], total: 1, skip: 0, limit: 100 };
      return {};
    });
    renderWithClient(<CstImportJobResolutionSection importJobId={7} customerGroup />);
    expect(await screen.findByTestId('cst-import-tab-customer')).toBeVisible();
    expect(screen.getByTestId('cst-import-tab-product')).toBeVisible();
    expect(screen.getByTestId('cst-import-tab-location')).toBeVisible();
    const row = await screen.findByRole('row', { name: /HiFi Corp/i });
    expect(within(row).getByText('30')).toBeVisible();
    await user.click(screen.getByTestId('cst-import-row-map-203'));
    expect(await screen.findByLabelText('Search Customer Master')).toBeVisible();
    expect(screen.getByTestId('cst-import-suggestion-cards-item-11')).toBeVisible();
  });
});
