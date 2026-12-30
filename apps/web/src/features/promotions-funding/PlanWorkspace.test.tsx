import React from 'react';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { renderWithProviders } from '@/test-utils/renderWithProviders';

import { lineIntelligence } from './lineSuggestion.fixture';
import { PlanWorkspace } from './PlanWorkspace';

vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
  usePathname: () => '/promotions',
}));

vi.mock('@/components/EnterpriseDataGrid', () => ({
  EnterpriseDataGrid: () => <div data-testid="mock-grid" />,
}));

vi.mock('@/features/commercial-planner/EntitySearchAutocomplete', () => ({
  EntitySearchAutocomplete: () => null,
}));

vi.mock('@/app/(app)/commercial-planner/cpor-cases/[id]/CporComparableCasesPanel', () => ({
  CporComparableCasesPanel: () => null,
}));

const baseCase = {
  id: 77,
  case_code: 'C26P00077',
  case_name: null,
  customer_name: 'Takealot',
  customer_code: 'CUST-000012',
  promotion_type: 'Sell out PP',
  window_start: '2026-10-01',
  window_end: '2026-10-31',
  status: 'proposed',
  workflow_status: 'pending_approval',
  currency_code: 'ZAR',
  roe_snapshot: null,
  fx_mode: 'booked',
  fx_proposed_rate: 18.42,
  missing_roe: true,
  allowed_next: ['approved', 'rejected', 'cancelled'],
  lines: [],
  flags: [],
  ttl_support_zar: 0,
  ttl_support_usd: null,
  needs_reapproval: true,
};

let detail: Record<string, unknown> = baseCase;
const intelligence = lineIntelligence;
let cipQty: Record<string, unknown> = { lines: [] };

vi.mock('@/lib/api', () => ({
  apiGet: vi.fn(async (url: string) => {
    if (url === '/api/v1/cpor/cases/77') return detail;
    if (url === '/api/v1/cpor/cases/77/cip-quantities') return cipQty;
    return {};
  }),
  apiPost: vi.fn(async () => ({})),
  apiPatch: vi.fn(async () => ({})),
  apiDownloadBlob: vi.fn(),
}));

function renderWorkspace() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return renderWithProviders(
    <QueryClientProvider client={qc}>
      <PlanWorkspace caseId={77} onBack={() => undefined} />
    </QueryClientProvider>,
  );
}

describe('PlanWorkspace approve / FX (N-0044, ported from CporCaseWorkspace)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    detail = baseCase;
    cipQty = { lines: [] };
  });

  it('approves with no rate typed: the stored rate for the case date books server-side', async () => {
    const { apiPost } = await import('@/lib/api');
    renderWorkspace();
    expect(await screen.findByTestId('plan-needs-reapproval')).toBeInTheDocument();
    const approve = screen.getByTestId('plan-approve');
    expect(approve).toHaveTextContent('Reapprove (over budget)');
    fireEvent.click(approve);
    expect(vi.mocked(apiPost)).not.toHaveBeenCalled();

    const rate = screen.getByTestId('plan-approve-fx-rate') as HTMLInputElement;
    expect(rate.value).toBe('');
    expect(screen.queryByTestId('plan-approve-fx-reason')).toBeNull();
    fireEvent.click(screen.getByTestId('plan-approve-confirm'));
    await waitFor(() =>
      expect(vi.mocked(apiPost)).toHaveBeenCalledWith('/api/v1/cpor/cases/77/transition', {
        action: 'approve',
        confirm_over_budget_reapproval: true,
        fx_rate: null,
      }),
    );
  });

  it('a manual rate needs a reason and carries it', async () => {
    const { apiPost } = await import('@/lib/api');
    renderWorkspace();
    fireEvent.click(await screen.findByTestId('plan-approve'));
    fireEvent.change(screen.getByTestId('plan-approve-fx-rate'), { target: { value: '18.9' } });
    const confirm = screen.getByTestId('plan-approve-confirm');
    expect(confirm).toBeDisabled();
    fireEvent.change(screen.getByTestId('plan-approve-fx-reason'), { target: { value: 'Hedge contract' } });
    expect(confirm).toBeEnabled();
    fireEvent.click(confirm);
    await waitFor(() =>
      expect(vi.mocked(apiPost)).toHaveBeenCalledWith('/api/v1/cpor/cases/77/transition', {
        action: 'approve',
        confirm_over_budget_reapproval: true,
        fx_rate: 18.9,
        fx_rate_reason: 'Hedge contract',
      }),
    );
  });

  it('sends confirm_over_budget_reapproval false when the case is within budget', async () => {
    detail = { ...baseCase, needs_reapproval: false };
    const { apiPost } = await import('@/lib/api');
    renderWorkspace();
    fireEvent.click(await screen.findByTestId('plan-approve'));
    fireEvent.click(screen.getByTestId('plan-approve-confirm'));
    await waitFor(() =>
      expect(vi.mocked(apiPost)).toHaveBeenCalledWith('/api/v1/cpor/cases/77/transition', {
        action: 'approve',
        confirm_over_budget_reapproval: false,
        fx_rate: null,
      }),
    );
  });

  it('says how a booked rate was chosen', async () => {
    detail = {
      ...baseCase,
      status: 'approved',
      roe_snapshot: 18.22,
      missing_roe: false,
      fx_booked: true,
      fx_booked_source: 'stored',
      fx_booked_rate_date: '2026-10-01',
    };
    renderWorkspace();
    expect(await screen.findByTestId('plan-fx-basis')).toHaveTextContent('stored daily rate for 2026-10-01');
  });

  it('shows the reason on a manual override', async () => {
    detail = {
      ...baseCase,
      status: 'approved',
      roe_snapshot: 17.8,
      missing_roe: false,
      fx_booked: true,
      fx_booked_source: 'manual_override',
      fx_override_reason: 'Hedge contract',
    };
    renderWorkspace();
    expect(await screen.findByTestId('plan-fx-basis')).toHaveTextContent('manual override: Hedge contract');
  });

  it('fills suggested quantities on a draft and says which typed ones it kept', async () => {
    detail = { ...baseCase, status: 'draft', allowed_next: ['proposed', 'cancelled'], needs_reapproval: false };
    const { apiPost } = await import('@/lib/api');
    vi.mocked(apiPost).mockResolvedValueOnce({ lines: [{ line_id: 1, blocks: false }], kept: [{ line_id: 2 }], blocks: false });
    renderWorkspace();
    const button = await screen.findByTestId('plan-use-cip-qty');
    expect(button).toBeEnabled();
    await userEvent.hover(button.parentElement ?? button);
    expect(await screen.findByRole('tooltip')).toHaveTextContent(
      'Fills empty lines with the suggested quantity. A quantity you typed is kept.',
    );
    fireEvent.click(button);
    await waitFor(() =>
      expect(vi.mocked(apiPost)).toHaveBeenCalledWith('/api/v1/cpor/cases/77/cip-quantities', {}),
    );
    expect(
      await screen.findByText('Filled 1 line with the suggested quantity. 1 typed quantity was kept.'),
    ).toBeInTheDocument();
  });

  it('shows import notes without a decision as information', async () => {
    detail = { ...baseCase, import_review: ['3 ended row(s) have no result.'], import_review_decide: false };
    renderWorkspace();
    const note = await screen.findByTestId('plan-import-review');
    expect(note).toHaveTextContent('About this imported case:3 ended row(s) have no result.');
    expect(note).not.toHaveTextContent('Check this');
  });

  it('shows a figure the imported file did not give as not in file, and what to check', async () => {
    detail = {
      ...baseCase,
      import_review: ['The rows give different statuses (ended 1, settled 2).'],
      lines: [
        {
          id: 9,
          product_id: 1,
          product_sku: 'SKU-9',
          product_name: 'Monitor',
          distributor_id: null,
          pod_quarter: '26Q4',
          srp: null,
          vat_rate: 0.15,
          dealer_margin_pct: null,
          not_in_file: ['dealer_margin_pct', 'srp'],
          margin_source: 'historical_import',
          cost_basis: 50,
          cost_source: 'historical_import',
          estimate_qty: 4,
          dealer_price: 90,
          support_unit: 10,
          ttl_support: 40,
          flags: ['no_distributor'],
        },
      ],
    };
    renderWorkspace();
    expect(await screen.findByTestId('plan-import-review')).toHaveTextContent('different statuses');
    fireEvent.click(await screen.findByRole('button', { name: /SKU-9/ }));
    await waitFor(() => expect(screen.getAllByText('Not in file').length).toBeGreaterThanOrEqual(2));
  });

  it('shows a line with no support due as 0 with the calculated figure beside it', async () => {
    detail = {
      ...baseCase,
      lines: [
        {
          id: 9,
          product_id: 1,
          product_sku: 'SKU-9',
          product_name: 'Monitor',
          distributor_id: null,
          pod_quarter: '26Q4',
          srp: 100,
          vat_rate: 0.15,
          dealer_margin_pct: 0.1,
          margin_source: 'historical_import',
          cost_basis: 50,
          cost_source: 'historical_import',
          estimate_qty: 4,
          dealer_price: 60,
          support_unit: -10,
          ttl_support: -40,
          counted: { support_unit: 0, ttl_support: 0 },
          no_support_due: true,
          flags: ['no_distributor'],
        },
      ],
    };
    renderWorkspace();
    fireEvent.click(await screen.findByRole('button', { name: /SKU-9/ }));
    expect(await screen.findByText(/^4 units · No support due \(calculated .*40/)).toBeInTheDocument();
    expect(screen.getByText(/this line counts as 0/)).toBeInTheDocument();
  });

  it('shows no total when the cost is missing on every line, and never R 0', async () => {
    const line = {
      id: 9, product_id: 1, product_sku: 'SKU-9', product_name: 'Monitor', distributor_id: null, pod_quarter: '26Q4',
      srp: 100, vat_rate: 0.15, dealer_margin_pct: 0.1, margin_source: 'historical_import', cost_basis: null, cost_source: null,
      estimate_qty: 4, dealer_price: 60, support_unit: -10, ttl_support: -40,
      counted: { support_unit: null, ttl_support: null }, no_support_due: false, cost_missing: true, flags: [],
    };
    detail = { ...baseCase, ttl_support_zar: null, lines: [line] };
    renderWorkspace();
    expect(await screen.findByText('Cost missing: the support is not known')).toBeInTheDocument();
    expect(screen.getByTestId('plan-total-support')).toHaveTextContent('—');
    expect(screen.getByTestId('plan-total-support')).not.toHaveTextContent('0');
  });

  it('labels the run-rate figure and hides unused history on the line drawer', async () => {
    detail = {
      ...baseCase,
      status: 'draft',
      lines: [
        {
          id: 9,
          product_id: 1,
          product_sku: 'SKU-9',
          product_name: 'Monitor',
          distributor_id: null,
          pod_quarter: '26Q4',
          srp: 100,
          vat_rate: 0.15,
          dealer_margin_pct: 0.1,
          margin_source: 'tenant',
          cost_basis: 50,
          cost_source: 'cst_reported',
          estimate_qty: 4,
          dealer_price: 90,
          support_unit: 10,
          ttl_support: 40,
          flags: ['observed_cover_high'],
        },
      ],
    };
    cipQty = {
      lines: [
        {
          line_id: 9,
          suggested_estimate_qty: 12,
          blocks: false,
          intelligence: intelligence(),
        },
      ],
    };
    renderWorkspace();
    const ledger = await screen.findByTestId('capability-ledger');
    expect(ledger).toHaveTextContent('sell-through run rate');
    expect(ledger).toHaveTextContent('reported stock');
    expect(ledger).toHaveTextContent('cover target');
    expect(ledger).toHaveTextContent('sell-through MAC');
    expect(ledger).not.toHaveTextContent(/lineup/i);
    expect(ledger).not.toHaveTextContent(/forecast/i);
    fireEvent.click(await screen.findByRole('button', { name: /SKU-9/ }));
    expect(await screen.findByText('Suggested price')).toBeInTheDocument();
    expect(screen.getByText('Suggested quantity')).toBeInTheDocument();
    expect(screen.getByText('Cost suggestion')).toBeInTheDocument();
    expect(screen.getByTestId('expected-units')).toHaveTextContent('149');
    expect(screen.getByTestId('tried-prices')).toHaveTextContent('Did not clear stock');
  });

  it('edits FX mode and the proposed rate on a draft through the existing PATCH', async () => {
    detail = { ...baseCase, status: 'draft', allowed_next: ['proposed', 'cancelled'], needs_reapproval: false };
    const { apiPatch } = await import('@/lib/api');
    renderWorkspace();
    fireEvent.click(await screen.findByTestId('plan-fx-mode-floating'));
    await waitFor(() =>
      expect(vi.mocked(apiPatch)).toHaveBeenCalledWith('/api/v1/cpor/cases/77', { fx_mode: 'floating' }),
    );
    fireEvent.change(screen.getByTestId('plan-fx-proposed-edit'), { target: { value: '19.05' } });
    fireEvent.click(screen.getByTestId('plan-fx-proposed-save'));
    await waitFor(() =>
      expect(vi.mocked(apiPatch)).toHaveBeenCalledWith('/api/v1/cpor/cases/77', { fx_proposed_rate: 19.05 }),
    );
  });

  it('locks FX edits outside draft/rejected', async () => {
    renderWorkspace();
    expect(await screen.findByTestId('plan-fx-mode-floating')).toBeDisabled();
    expect(screen.queryByTestId('plan-fx-proposed-edit')).toBeNull();
  });

  it('routes settle to the desk instead of posting it from the planner', async () => {
    detail = { ...baseCase, status: 'ended', allowed_next: ['settled', 'cancelled'], needs_reapproval: false };
    renderWorkspace();
    const desk = await screen.findByTestId('plan-open-desk');
    expect(desk).toHaveTextContent('Settle on the desk');
    expect(desk).toHaveAttribute('href', '/commercial-planner/cpor-cases/77');
    expect(screen.queryByTestId('plan-settle')).toBeNull();
  });

  it('requires a reason before a manual end (Warren, 27 Nov: end before sales cover the window)', async () => {
    detail = { ...baseCase, status: 'active', allowed_next: ['ended', 'cancelled'], needs_reapproval: false };
    const { apiPost } = await import('@/lib/api');
    renderWorkspace();
    fireEvent.click(await screen.findByTestId('plan-end'));
    expect(vi.mocked(apiPost)).not.toHaveBeenCalled();
    expect(screen.getByTestId('plan-end-confirm')).toBeDisabled();
    fireEvent.change(screen.getByTestId('plan-end-reason'), { target: { value: 'Customer pulled the week' } });
    fireEvent.click(screen.getByTestId('plan-end-confirm'));
    await waitFor(() =>
      expect(vi.mocked(apiPost)).toHaveBeenCalledWith('/api/v1/cpor/cases/77/transition', {
        action: 'end',
        comment: 'Customer pulled the week',
      }),
    );
  });

  it('shows the PM comment on a rejected plan (was a workspace header chip)', async () => {
    detail = {
      ...baseCase,
      status: 'rejected',
      allowed_next: ['proposed', 'cancelled'],
      needs_reapproval: false,
      last_comment: 'Support too high for Q4',
    };
    renderWorkspace();
    expect(await screen.findByTestId('plan-last-comment')).toHaveTextContent('PM comment: Support too high for Q4');
  });
});
