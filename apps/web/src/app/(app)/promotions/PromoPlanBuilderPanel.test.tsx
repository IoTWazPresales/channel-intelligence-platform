import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { describe, expect, it, vi } from 'vitest';

import { PromoPlanBuilderPanel } from './PromoPlanBuilderPanel';

const { get, post, put } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), put: vi.fn() }));
vi.mock('@/lib/api', () => ({ apiGet: get, apiPost: post, apiPut: put, safeDisplayError: (e: unknown) => String(e) }));
vi.mock('@/features/tenant/useLineIdentifierPreference', () => ({
  useLineIdentifierPreference: () => ({ columns: () => [] }),
}));
vi.mock('@/features/commercial-planner/EntitySearchAutocomplete', () => ({
  EntitySearchAutocomplete: () => null,
}));
vi.mock('@/components/EnterpriseDataGrid', () => ({
  EnterpriseDataGrid: ({ rowData, columnDefs }: {
    rowData: Array<{ row_key: string; [key: string]: unknown }>;
    columnDefs: Array<{ field?: string; headerName?: string;
      valueFormatter?: (p: unknown) => string }>;
  }) => <div>{columnDefs.map((col) => <div key={col.field ?? col.headerName}>
    {col.headerName}
    {rowData.map((row) => <span key={row.row_key}>
      {col.valueFormatter
        ? col.valueFormatter({ value: row[col.field ?? ''], data: row })
        : String(row[col.field ?? ''] ?? '')}
    </span>)}
  </div>)}</div>,
}));

describe('sell-through planner presentation', () => {
  it('shows only customer cover and missing quantities as unavailable', async () => {
    get.mockResolvedValue({
      lines: [{ row_key: '1', product_id: 1, srp: null, suggested_estimate_qty: null,
        suggested_cost_basis: null, flags: ['cip_qty_unavailable'],
        promotion_evidence: { listing: { listed: null, data_unavailable: true },
          competitor_price: { data_unavailable: true }, observed_cover: { weeks: 4 } } }],
      budget_check: { tracks: { money: { status: 'not_available', planned_reservation_usd: null } } },
    });
    render(<QueryClientProvider client={new QueryClient()}><PromoPlanBuilderPanel /></QueryClientProvider>);
    fireEvent.change(screen.getByTestId('b4-seed-case-id'), { target: { value: '1' } });
    fireEvent.click(screen.getByTestId('b4-build-draft'));
    await waitFor(() => expect(screen.getByTestId('b4-draft-summary')).toBeInTheDocument());
    expect(screen.getByText('Customer cover 4w')).toBeInTheDocument();
    expect(screen.getAllByText('Not available yet').length).toBeGreaterThan(0);
    expect(screen.queryByText(/Not listed|No competitor price/)).not.toBeInTheDocument();
    expect(screen.getByText('Cost evidence')).toBeInTheDocument();
    expect(screen.queryByText('Buckets')).not.toBeInTheDocument();
    expect(screen.getByTestId('b4-draft-summary')).toHaveTextContent('Not available yet');
  });
});

const draftLine = {
  row_key: '1',
  product_id: 1,
  srp: 10,
  suggested_estimate_qty: 4,
  suggested_cost_basis: 2,
  flags: [],
};

function renderPanel() {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <PromoPlanBuilderPanel />
    </QueryClientProvider>,
  );
}

async function proposeFromSeed() {
  fireEvent.change(screen.getByTestId('b4-seed-case-id'), { target: { value: '1' } });
  fireEvent.click(screen.getByTestId('b4-build-draft'));
  await waitFor(() => expect(screen.getByTestId('b4-draft-summary')).toBeInTheDocument());
}

describe('planned dates', () => {
  it('sends both dates with the draft and the case, says what was assumed, and shows a failed load', async () => {
    get.mockImplementation(async (url: string) => (
      String(url).includes('promo-plan-draft')
        ? { lines: [draftLine], window_start: '2026-10-01', window_end: '2026-12-31', window_assumed: true,
            promotion_type: 'Sell-Through PP', promotion_type_assumed: true }
        : {}
    ));
    post.mockResolvedValue({ case_id: 9, case_code: 'C9', budget_status: 'ok', line_ids: [1] });
    renderPanel();
    await proposeFromSeed();
    expect(screen.getByTestId('b4-suggestion-basis')).toHaveTextContent('assumed, no type chosen');
    expect(screen.getByTestId('b4-suggestion-basis')).toHaveTextContent('the whole quarter is used');

    fireEvent.change(screen.getByTestId('b4-window-start'), { target: { value: '2027-01-11' } });
    expect(screen.getByTestId('b4-create-case')).toBeDisabled();
    fireEvent.change(screen.getByTestId('b4-window-end'), { target: { value: '2027-01-24' } });
    fireEvent.click(screen.getByTestId('b4-create-case'));
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith(
        '/api/v1/cpor/intelligence/promo-plan-draft/create-case',
        expect.objectContaining({ window_start: '2027-01-11', window_end: '2027-01-24' }),
      ),
    );
    get.mockRejectedValue(new Error('offline'));
    fireEvent.click(screen.getByTestId('b4-build-draft'));
    expect(await screen.findByTestId('b4-draft-error')).toHaveTextContent('could not be loaded');
  });
});

describe('create-from-planner channel and promotion type', () => {
  it('sends the chosen channel and promotion type on create', async () => {
    get.mockImplementation(async (url: string) => {
      if (String(url).includes('tenant-commercial-profile')) {
        return {
          cpor_channels: ['reseller', 'disti'],
          cpor_promotion_types: ['Sell-Through PP', 'Price PP'],
        };
      }
      return {
        lines: [draftLine],
        budget_check: { tracks: { money: { status: 'ok', planned_reservation_usd: null } } },
      };
    });
    post.mockResolvedValue({ case_id: 9, case_code: 'C9', budget_status: 'ok', line_ids: [1] });
    renderPanel();
    await proposeFromSeed();
    expect(screen.getByTestId('b4-seed-keeps-channel')).toHaveTextContent(
      'A seed case keeps its own channel and type.',
    );
    const channelSelect = await screen.findByRole('combobox', { name: 'Channel' });
    const typeSelect = screen.getByRole('combobox', { name: 'Promotion type' });
    await waitFor(() => expect(channelSelect).toBeEnabled());
    fireEvent.mouseDown(channelSelect);
    fireEvent.click(await screen.findByRole('option', { name: 'disti' }));
    fireEvent.mouseDown(typeSelect);
    fireEvent.click(await screen.findByRole('option', { name: 'Price PP' }));
    fireEvent.click(screen.getByTestId('b4-create-case'));
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith(
        '/api/v1/cpor/intelligence/promo-plan-draft/create-case',
        expect.objectContaining({ channel: 'disti', promotion_type: 'Price PP' }),
      ),
    );
  });

  it('preselects the only saved channel and promotion type', async () => {
    get.mockImplementation(async (url: string) => {
      if (String(url).includes('tenant-commercial-profile')) {
        return { cpor_channels: ['reseller'], cpor_promotion_types: ['Sell-Through PP'] };
      }
      return {
        lines: [draftLine],
        budget_check: { tracks: { money: { status: 'ok', planned_reservation_usd: null } } },
      };
    });
    post.mockResolvedValue({ case_id: 9, case_code: 'C9', budget_status: 'ok', line_ids: [1] });
    renderPanel();
    await waitFor(() => expect((screen.getByTestId('b4-channel') as HTMLInputElement).value).toBe('reseller'));
    expect((screen.getByTestId('b4-promotion-type') as HTMLInputElement).value).toBe('Sell-Through PP');
    await proposeFromSeed();
    fireEvent.click(screen.getByTestId('b4-create-case'));
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith(
        '/api/v1/cpor/intelligence/promo-plan-draft/create-case',
        expect.objectContaining({ channel: 'reseller', promotion_type: 'Sell-Through PP' }),
      ),
    );
  });

  it('shows the not-configured notice and does not invent a channel or type', async () => {
    get.mockImplementation(async (url: string) => {
      if (String(url).includes('tenant-commercial-profile')) {
        return { cpor_channels: [], cpor_promotion_types: [] };
      }
      return {};
    });
    renderPanel();
    const notice = await screen.findByTestId('tenant-config-notice');
    expect(notice).toHaveTextContent(/no channel is saved for this tenant/i);
    expect(notice).toHaveTextContent(/no promotion type is saved for this tenant/i);
    expect((screen.getByTestId('b4-channel') as HTMLInputElement).value).toBe('');
    expect((screen.getByTestId('b4-promotion-type') as HTMLInputElement).value).toBe('');
  });
});

describe('planned reservation and promotion types', () => {
  const withBudget = (budget_check: object, used: object = { saved: [], suggested: [] }) =>
    get.mockImplementation(async (url: string) => {
      if (String(url).includes('promotion-types/used')) return used;
      if (String(url).includes('/auth/me')) return { role: 'admin' };
      if (String(url).includes('tenant-commercial-profile')) return { cpor_channels: ['reseller'], cpor_promotion_types: [] };
      return { lines: [draftLine], budget_check };
    });

  it('says a partial reservation is partial and names who has no terms', async () => {
    withBudget({
      period_label: '2026Q2',
      reservation_status: 'partial',
      reservation_coverage: {
        status: 'partial', items_total: 177, items_used: 38, units_total: 9, units_used: 3,
        skipped: [
          { reason: 'missing_distributor_terms', items: 100, units: 6 },
          { reason: 'missing_sku_assumption', items: 39, units: 6 },
        ],
        missing_distributor_terms: [{ id: 4, name: 'Distributor Four', items: 139 }],
      },
      tracks: { money: { status: 'partial', planned_reservation_usd: 500, drawn_cpor_usd: 900 } },
    });
    renderPanel();
    await proposeFromSeed();
    expect(screen.getByTestId('b4-reservation')).toHaveTextContent('covers 38 of 177 line-up items for 2026Q2');
    expect(screen.getByTestId('b4-reservation')).toHaveTextContent('No terms for Distributor Four.');
    expect(screen.getByTestId('sku-gaps-link')).toHaveAttribute('href', '/costs?quarter=2026Q2');
    expect(screen.queryByTestId('b4-over-budget-warn')).not.toBeInTheDocument();
    expect(screen.getByTestId('b4-create-case')).toBeEnabled();
  });

  it('saves a type already used on the tenant’s cases with one press, keeping the saved ones', async () => {
    put.mockResolvedValue({});
    withBudget({}, { saved: ['Kept'], suggested: [{ promotion_type: 'Used type', cases: 95 }] });
    renderPanel();
    const button = await screen.findByRole('button', { name: 'Save Used type (95 cases)' });
    await waitFor(() => expect(button).toBeEnabled());
    fireEvent.click(button);
    await waitFor(() =>
      expect(put).toHaveBeenCalledWith('/api/v1/auth/tenant-commercial-profile', {
        cpor_promotion_types: ['Kept', 'Used type'],
      }),
    );
  });
});
