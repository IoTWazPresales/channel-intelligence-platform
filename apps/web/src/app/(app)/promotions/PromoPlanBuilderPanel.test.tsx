import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { describe, expect, it, vi } from 'vitest';

import { PromoPlanBuilderPanel } from './PromoPlanBuilderPanel';

const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock('@/lib/api', () => ({ apiGet: get, apiPost: post }));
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
