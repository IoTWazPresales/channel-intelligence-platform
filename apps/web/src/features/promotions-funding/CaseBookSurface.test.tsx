import React from 'react';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { renderWithProviders } from '@/test-utils/renderWithProviders';
import { setMoneyFormat } from '@/features/settings/moneyFormat';

import { CaseBookSurface } from './CaseBookSurface';

vi.mock('next/navigation', () => ({
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
  usePathname: () => '/commercial-planner/cpor-cases',
}));

vi.mock('@/features/commercial-planner/EntitySearchAutocomplete', () => ({
  EntitySearchAutocomplete: () => null,
}));

vi.mock('@/components/EnterpriseDataGrid', () => ({
  EnterpriseDataGrid: ({ rowData }: { rowData: { case_code: string }[] }) => (
    <div data-testid="case-book-grid">{rowData.map((r) => r.case_code).join(',')}</div>
  ),
}));

const listPayload = {
  items: [
    {
      id: 9,
      case_code: 'C24447247',
      customer_name: 'Credit customer',
      customer_code: 'CR',
      promotion_type: 'Sell out PP',
      window_start: '2024-01-01',
      window_end: '2024-01-31',
      status: 'ended',
      workflow_status: 'ended',
      currency_code: 'ZAR',
      ttl_support_zar: 0,
      owed_amount: 0,
      outstanding_amount: 0,
      line_count: 1,
      no_support_due_lines: 1,
      no_support_due_calculated: -1050.48,
      estimate_qty_sum: 10,
      settle_readiness: {
        fx_declared: true,
        roe_snapshot: 18.78,
        fx_mode_declared: false,
        fx_settle_allowed: false,
        open_assumption_count: 0,
        claim_evidence_count: 0,
      },
      allowed_next: ['settled'],
    },
    {
      id: 10,
      case_code: 'C26ENDED',
      customer_name: 'Metro',
      customer_code: 'M',
      promotion_type: 'Sell out PP',
      window_start: '2026-01-01',
      window_end: '2026-01-31',
      status: 'ended',
      workflow_status: 'ended',
      currency_code: 'ZAR',
      ttl_support_zar: 5000,
      owed_amount: 5000,
      outstanding_amount: 5000,
      estimate_qty_sum: 20,
      settle_readiness: {
        fx_declared: true,
        roe_snapshot: 18,
        fx_mode_declared: false,
        fx_settle_allowed: false,
        open_assumption_count: 0,
        claim_evidence_count: 0,
      },
      allowed_next: ['settled'],
    },
    {
      id: 11,
      case_code: 'CSETTLED',
      customer_name: 'Settled Co',
      customer_code: 'S',
      promotion_type: 'Sell out PP',
      window_start: '2025-01-01',
      window_end: '2025-01-31',
      status: 'settled',
      workflow_status: 'settled',
      currency_code: 'ZAR',
      ttl_support_zar: 9000,
      owed_amount: 9000,
      outstanding_amount: 9000,
      estimate_qty_sum: 5,
      settle_readiness: {
        fx_declared: true,
        roe_snapshot: 18,
        fx_mode_declared: false,
        fx_settle_allowed: false,
        open_assumption_count: 0,
        claim_evidence_count: 0,
      },
      allowed_next: [],
    },
    {
      id: 12,
      case_code: 'CNONE',
      customer_name: 'Nothing due',
      customer_code: 'N',
      promotion_type: 'Sell out PP',
      window_start: '2026-02-01',
      window_end: '2026-02-28',
      status: 'proposed',
      workflow_status: 'proposed',
      currency_code: 'ZAR',
      ttl_support_zar: 0,
      owed_amount: 0,
      outstanding_amount: 0,
      line_count: 2,
      no_support_due_lines: 2,
      no_support_due_calculated: -200,
      estimate_qty_sum: 5,
      settle_readiness: { fx_declared: false, roe_snapshot: null, fx_mode_declared: false, fx_settle_allowed: false },
      allowed_next: ['approved'],
    },
  ],
  total: 4,
  page: 1,
  page_size: 500,
  status_counts: { ended: 2, proposed: 3, settled: 210, draft: 3 },
  no_support_due_counts: { ended: 1, proposed: 1 },
  test_data_count: 7,
};

const bookPayload = {
  open_case_count: 78,
  book_total: 6_021_148.88,
  settled_amount: 0,
  outstanding_amount: 6_021_148.88,
  blocked_amount: 6_022_199.36,
  currency_code: 'ZAR',
};

const portfolioPayload = {
  cases_in_scope: 304,
  lines_included: 621,
  evidence_basis_mix: { claim_evidenced: 0, source_attested: 230, none: 74 },
  totals: {
    support_usd: 1_617_054,
    support_zar: 28_862_698,
    estimate_qty: 48_463,
    result_qty: 29_970,
    delivery_rate: 0.618,
    support_per_unit_sold_usd: 53.96,
    support_per_unit_sold_zar: 963,
  },
  claim_evidenced_only: { cases_in_scope: 0, delivery_rate: null },
  by_bu: [{ bu: 'NB', support_usd: 900_000, support_zar: 16_000_000 }],
  by_promotion_type: [{ promotion_type: 'Sell out PP', support_usd: 1_000_000, support_zar: 18_000_000 }],
  incremental_unit_cost: { cases_ok: 8, cases_flagged: 192, cases_evaluated: 200, avg_cost_per_incremental_unit_usd: 70.62 },
};

const normsPayload = {
  trailing_quarters: 4,
  window_quarters: ['2025Q4', '2026Q1', '2026Q2', '2026Q3'],
  anchor_quarter: '2026Q3',
  by_customer: [
    {
      customer_id: 12,
      customer_code: 'CUST-000012',
      customer_name: 'Takealot',
      quarters_present: 3,
      absolute_support_usd_avg: 1000,
      absolute_support_zar_avg: 18_000,
      support_pct_of_srp_avg: 0.052,
    },
  ],
};

const { apiGetMock } = vi.hoisted(() => ({
  apiGetMock: vi.fn((url: string) => {
    if (url.includes('/intelligence/portfolio')) return Promise.resolve(portfolioPayload);
    if (url.includes('/intelligence/norms')) return Promise.resolve(normsPayload);
    if (url.includes('/settlement/book')) return Promise.resolve(bookPayload);
    if (url.includes('/cpor/cases')) return Promise.resolve(listPayload);
    return Promise.resolve({});
  }),
}));

vi.mock('@/lib/api', () => ({
  apiGet: (url: string) => apiGetMock(url),
  apiPost: vi.fn(),
}));

describe('CaseBookSurface', () => {
  beforeEach(() => {
    setMoneyFormat({ locale: 'en-ZA', primaryCurrency: 'ZAR' });
    apiGetMock.mockClear();
  });

  it('loads the case book with reporting-only customers by default', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderWithProviders(
      <QueryClientProvider client={qc}>
        <CaseBookSurface />
      </QueryClientProvider>,
    );
    await waitFor(() =>
      expect(apiGetMock.mock.calls.some(([u]) => String(u).includes('reporting_only=true'))).toBe(true),
    );
  });

  it('does not mount the settlement desk and labels open-book vs FX-blocked scopes', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderWithProviders(
      <QueryClientProvider client={qc}>
        <CaseBookSurface />
      </QueryClientProvider>,
    );
    await waitFor(() => expect(screen.getByTestId('funding-case-book')).toBeInTheDocument());
    await waitFor(() => expect(screen.getByTestId('case-book-grid')).toHaveTextContent('C24447247'));
    expect(screen.queryByTestId('settlement-container')).toBeNull();
    expect(screen.queryByTestId('settlement-scope-bar')).toBeNull();
    expect(screen.getByText(/Open book total/i)).toBeInTheDocument();
    expect(screen.getByText(/open cases \(draft and ended/i)).toBeInTheDocument();
    expect(screen.getByText('Paid on the open book')).toBeInTheDocument();
    expect(screen.getByText(/USD pending-report rows do not pay this ZAR book/i)).toBeInTheDocument();
    // Support below zero is not a credit and waits on nothing; the calculated figure stays beside the 0.
    expect(screen.queryByText(/stored credit/i)).toBeNull();
    const none = screen.getByTestId('case-book-no-support-due');
    expect(none).toHaveTextContent(/C24447247.*No support due \(calculated -R\s?1,1.?K\).*CNONE/);
    expect(screen.getByText(/^The cost is already lower/)).toBeInTheDocument();
    // Its own list, not the approvals: 3 are proposed, one of them owes nothing.
    expect(screen.getByRole('button', { name: /^No support due · 2$/ })).toBeInTheDocument();
    for (const b of screen.getAllByRole('button', { name: /Awaiting approval/ })) expect(b).toHaveTextContent(/2/);
    expect(screen.getByText(/excludes settled cases/i)).toBeInTheDocument();
    expect(screen.getByText(/FX blocked · 1/)).toBeInTheDocument();
    expect(screen.getByTestId('fx-declare-mode')).toHaveTextContent(/Declare booked FX mode · 3/);
    expect(screen.getByText(/No cases are missing a rate/i)).toBeInTheDocument();
    expect(screen.queryByTestId('fx-backfill-suggest')).toBeNull();
    expect(screen.getByText(/Test data · 7/)).toBeInTheDocument();
    const grid = screen.getByTestId('case-book-grid');
    const overlay = screen.getByTestId('cpor-payment-overlay');
    expect(grid.compareDocumentPosition(overlay) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getByTestId('case-book-lifecycle')).toBeInTheDocument();
  });

  it('mounts the portfolio read collapsed after the ageing grid, money through DualMoney (N-0044)', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderWithProviders(
      <QueryClientProvider client={qc}>
        <CaseBookSurface />
      </QueryClientProvider>,
    );
    const panel = await screen.findByTestId('case-book-portfolio-read');
    expect(panel).toHaveTextContent('Portfolio — every case still in the book');
    const ageing = screen.getByTestId('case-book-ageing');
    expect(ageing.compareDocumentPosition(panel) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    const toggle = screen.getByTestId('case-book-portfolio-toggle');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByTestId('portfolio-support')).toBeNull();

    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(document.getElementById(toggle.getAttribute('aria-controls') ?? '')).not.toBeNull();
    const support = await screen.findByTestId('portfolio-support');
    expect(support).toHaveTextContent(/^R /);
    expect(screen.getByTestId('portfolio-support-usd')).toHaveTextContent(/\$\s?1[\s,.]?617[\s,.]?054[.,]00 · Σ per-line booked USD/);
    expect(screen.getByTestId('portfolio-per-unit-usd')).toHaveTextContent(/\$\s?53[.,]96/);
    expect(screen.getByTestId('case-book-portfolio-top')).toHaveTextContent('Top BU · NB');
    expect(await screen.findByTestId('portfolio-norm-12')).toBeInTheDocument();
    expect(screen.getByText('Takealot')).toBeInTheDocument();
    expect(screen.getByText(/5\.2% of SRP · 3Q present/)).toBeInTheDocument();
    // Trimmed: no do-not-build incremental-unit tile, no support-bias block, no empty claim-only line.
    expect(screen.queryByText(/incremental unit/i)).toBeNull();
    expect(screen.queryByText(/Support bias/i)).toBeNull();
    expect(screen.queryByText(/claim-evidenced only/i)).toBeNull();
  });

  it('lists a case that was paid more than it owes by itself, not under the blocked cases', async () => {
    const overpaid = {
      ...listPayload.items[0],
      id: 20,
      case_code: 'COVERPAID',
      paid_amount_sum: 100,
      outstanding_amount: -100,
    };
    const usual = apiGetMock.getMockImplementation();
    apiGetMock.mockImplementation((url: string) =>
      url.includes('/cpor/cases') ? Promise.resolve({ ...listPayload, items: [overpaid], total: 1 }) : usual!(url),
    );
    renderWithProviders(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <CaseBookSurface />
      </QueryClientProvider>,
    );
    const own = await screen.findByTestId('case-book-below-zero');
    apiGetMock.mockImplementation(usual!);
    expect(own).toHaveTextContent(/COVERPAID.*Owed R\s?0.*paid R\s?100/);
    expect(screen.getByText('Outstanding below zero · 1')).toBeInTheDocument();
    expect(screen.getByText('No FX-blocked cases in this page.')).toBeInTheDocument();
  });

  it('shows support that is not known as a dash, never as 0', async () => {
    const usual = apiGetMock.getMockImplementation();
    const none = { support_usd: null, support_zar: null, support_per_unit_sold_usd: null, support_per_unit_sold_zar: null };
    apiGetMock.mockImplementation((url: string) =>
      url.includes('/intelligence/portfolio')
        ? Promise.resolve({
            ...portfolioPayload,
            totals: { ...portfolioPayload.totals, ...none },
            by_bu: [{ bu: 'NB', ...none }],
            by_promotion_type: [],
          })
        : usual!(url),
    );
    renderWithProviders(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <CaseBookSurface />
      </QueryClientProvider>,
    );
    fireEvent.click(await screen.findByTestId('case-book-portfolio-toggle'));
    expect(await screen.findByTestId('portfolio-support')).toHaveTextContent(/^—Cost missing$/);
    apiGetMock.mockImplementation(usual!);
    expect(screen.getByTestId('portfolio-per-unit')).toHaveTextContent(/^—Cost missing$/);
    expect(screen.getByTestId('portfolio-top-bu')).toHaveTextContent(/^—Cost missing$/);
    expect(screen.getByText('Cost missing: the support is not known')).toBeInTheDocument();
  });
});
