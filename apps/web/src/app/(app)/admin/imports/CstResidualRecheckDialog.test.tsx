import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { apiGet, apiPost } from '@/lib/api';
import { renderWithProviders } from '@/test-utils/renderWithProviders';

import { CstResidualRecheckDialog } from './CstResidualRecheckDialog';

vi.mock('@/lib/api', () => ({
  apiGet: vi.fn(),
  apiPost: vi.fn(),
  safeDisplayError: (error: unknown) => (error instanceof Error ? error.message : String(error)),
}));

const figures = {
  units_sold: 3, reported_soh: null, in_transit_units: null, on_order_units: null,
  unit_sell_price: null, unit_promo_price: null, realised_unit_price: null, unit_cost: null, unit_mac: null,
};
const result = {
  token: 'a'.repeat(64),
  rows_to_load: 2, rows_still_held: 1, rows_with_steward_decisions: 1, rows_matching_but_blocked: 0,
  facts_to_insert: 1, facts_to_update: 1, older_facts_to_retire: 0, older_facts_to_partly_replace: 0,
  previous_last_report_received: '2026-01-05', last_report_received: '2026-11-30',
  report_weeks_to_mark_received: ['2026-11-30'],
  file_period_changes: [{ filename: 'Makro_Compiled.xlsx', before: '2026-01-05', after: '2026-11-30' }],
  held_products: [{ token: 'unmatched-1', rows: 1 }],
  fact_changes: [{
    key: 'fact-a', action: 'update', site: 'Bloemfontein Main Store', product_id: 12, product: 'Model A',
    week: '2026-01-05', previous_vat_basis: 'ex_vat', vat_basis: 'ex_vat',
    before: figures, after: { ...figures, units_sold: 31 },
  }, {
    key: 'fact-b', action: 'insert', site: 'North Store', product_id: 13, product: 'Model B',
    week: '2026-11-30', previous_vat_basis: null, vat_basis: 'ex_vat',
    before: null, after: figures,
  }],
};

function renderDialog(onQueued = vi.fn()) {
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  const user = userEvent.setup();
  renderWithProviders(
    <QueryClientProvider client={client}>
      <CstResidualRecheckDialog jobId={1703} onQueued={onQueued} />
    </QueryClientProvider>,
  );
  return { onQueued, user };
}

describe('CstResidualRecheckDialog', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(apiGet).mockResolvedValue(result);
    vi.mocked(apiPost).mockResolvedValue({ async: true, status: 'running' });
  });

  it('shows totals first and opens each group of fact details on demand', async () => {
    const { onQueued, user } = renderDialog();
    await user.click(screen.getByRole('button', { name: 'Preview held rows' }));
    const existingDetails = await screen.findByRole('button', { name: 'Existing fact details (1)' });
    const newDetails = screen.getByRole('button', { name: 'New fact details (1)' });
    expect(screen.getByText('New facts')).toHaveTextContent('New facts 1');
    expect(screen.getByText('Existing facts to update')).toHaveTextContent('Existing facts to update 1');
    expect(screen.getByText(/Last report received: 2026-01-05.*2026-11-30/)).toBeVisible();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();

    await user.click(existingDetails);
    const table = await screen.findByRole('table', { name: 'Proposed fact changes' });
    expect(within(table).getByText('Bloemfontein Main Store')).toBeVisible();
    expect(within(table).queryByText('North Store')).not.toBeInTheDocument();
    expect(within(table).getByText(/Units sold: 3 → 31/)).toBeVisible();
    expect(screen.getByText(/Last report received: 2026-01-05 → 2026-11-30/)).toBeVisible();
    await user.click(newDetails);
    expect(within(table).getByText('North Store')).toBeVisible();
    expect(within(table).queryByText('Bloemfontein Main Store')).not.toBeInTheDocument();
    await user.click(newDetails);
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
    expect(apiGet).toHaveBeenCalledWith('/api/v1/imports/jobs/1703/cst-recheck-preview');
    expect(apiPost).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: 'Confirm changes' }));
    expect(apiPost).toHaveBeenCalledWith('/api/v1/imports/jobs/1703/cst-load', { preview_token: result.token });
    expect(onQueued).toHaveBeenCalledOnce();
  });

  it('requires refreshing and confirming again after a stale preview', async () => {
    vi.mocked(apiPost).mockRejectedValueOnce(new Error('Open a fresh preview before confirming.'));
    const { user } = renderDialog();
    await user.click(screen.getByRole('button', { name: 'Preview held rows' }));
    await screen.findByRole('button', { name: 'Existing fact details (1)' });
    await user.click(screen.getByRole('button', { name: 'Confirm changes' }));
    expect(await screen.findByText('Open a fresh preview before confirming.')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Confirm changes' })).toBeDisabled();

    vi.mocked(apiGet).mockResolvedValue({ ...result, token: 'b'.repeat(64) });
    await user.click(screen.getByRole('button', { name: 'Refresh preview' }));
    await screen.findByRole('button', { name: 'Existing fact details (1)' });
    expect(apiPost).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole('button', { name: 'Confirm changes' }));
    expect(apiPost).toHaveBeenLastCalledWith('/api/v1/imports/jobs/1703/cst-load', { preview_token: 'b'.repeat(64) });
  });
});
