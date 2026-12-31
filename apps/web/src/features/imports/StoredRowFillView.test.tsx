import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { renderWithProviders } from '@/test-utils/renderWithProviders';

import { ProductMasterGapTabs } from './ProductMasterGapTabs';

const apiGet = vi.hoisted(() => vi.fn());
const apiPost = vi.hoisted(() => vi.fn());

vi.mock('@/lib/api', () => ({
  apiGet,
  apiPost,
  safeDisplayError: (err: unknown) => (err instanceof Error ? err.message : 'error'),
}));

type Row = { key: string; code: string };
vi.mock('@/components/EnterpriseDataGrid', () => ({
  EnterpriseDataGrid: ({
    rowData,
    gridOptions,
  }: {
    rowData: Row[];
    gridOptions: { onSelectionChanged?: (e: { api: { getSelectedRows: () => Row[] } }) => void };
  }) => (
    <div>
      {rowData.map((row) => (
        <button key={row.key} onClick={() => gridOptions.onSelectionChanged?.({ api: { getSelectedRows: () => [row] } })}>
          pick {row.code}
        </button>
      ))}
    </div>
  ),
}));

const ROOT = '/api/v1/product-master-gaps/stored-rows';
const code = {
  key: 'k1', stamp: 's1', code: 'X1504', account: 'Shop', step: 'Model name', note: null, product: 'X1504VAP',
  part_number: 'PN1', rows: 368, units: 3000, facts_new: 360, facts_changed: 6, job_ids: [1703],
};
const listed = {
  label: 'Customer sell-through', open_rows: 79674, rows: 368, units: 3000, codes: [code],
  left_out: [{ reason: 'ignored', label: 'A person ignored the code', rows: 3024 }],
};
const step = {
  fill_id: 7, filled_at: '2026-12-31T00:00:00Z', filled_by: 'Ann', codes: 1, rows: 368, units: 3000,
  undone_at: null, undone_by: null,
};

function open() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  renderWithProviders(
    <QueryClientProvider client={client}>
      <ProductMasterGapTabs />
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole('tab', { name: 'Stored rows to fill' }));
}

describe('StoredRowFillView', () => {
  beforeEach(() => {
    apiGet.mockReset();
    apiPost.mockReset();
    apiGet.mockImplementation(async (url: string) => {
      if (url.endsWith('/steps')) return { steps: [step] };
      if (url.endsWith('/other-products')) return { rows: 1, codes: [{ ...code, key: 'o1', code: 'OTHER' }] };
      if (url.startsWith(ROOT)) return listed;
      return { rows: [], total: 0, truncated: false, data_unavailable: false };
    });
  });

  it('shows what would be filled and what is left out, and why', async () => {
    open();
    const summary = await screen.findByTestId('srf-summary');
    expect(summary).toHaveTextContent('1 code · 368 rows');
    expect(summary).toHaveTextContent('A person ignored the code');
    expect(screen.getByTestId('srf-fill')).toBeDisabled();
    expect(apiPost).not.toHaveBeenCalled();
  });

  it('fills only the picked codes, and only after the confirmation', async () => {
    apiPost.mockResolvedValue(step);
    open();
    fireEvent.click(await screen.findByText('pick X1504'));
    fireEvent.click(screen.getByTestId('srf-fill'));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByTestId('srf-confirm-text')).toHaveTextContent('360 figures new, 6 figures changed');
    expect(apiPost).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Fill' }));
    await waitFor(() =>
      expect(apiPost).toHaveBeenCalledWith(`${ROOT}/customer_sell_through/fill`, {
        picks: [{ key: 'k1', stamp: 's1' }],
        confirm: true,
      }),
    );
    expect(await screen.findByTestId('srf-banner')).toHaveTextContent('Filled 368 rows of 1 code');
  });

  it('says why nothing was filled and reads the list again', async () => {
    apiPost.mockRejectedValue(new Error('The list changed. Open it again.'));
    open();
    fireEvent.click(await screen.findByText('pick X1504'));
    fireEvent.click(screen.getByTestId('srf-fill'));
    const before = apiGet.mock.calls.filter(([url]) => url === `${ROOT}/customer_sell_through`).length;
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Fill' }));
    expect(await screen.findByTestId('srf-banner')).toHaveTextContent('Open it again');
    await waitFor(() =>
      expect(apiGet.mock.calls.filter(([url]) => url === `${ROOT}/customer_sell_through`).length).toBe(before + 1),
    );
  });

  it('undoes a step after a confirmation', async () => {
    apiPost.mockResolvedValue({});
    open();
    fireEvent.click(await screen.findByRole('button', { name: 'Undo' }));
    const dialog = await screen.findByRole('dialog');
    expect(apiPost).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Undo the step' }));
    await waitFor(() => expect(apiPost).toHaveBeenCalledWith(`${ROOT}/steps/7/undo`));
  });

  it('opens the list of other products only when asked, with nothing to change them', async () => {
    open();
    await screen.findByTestId('srf-summary');
    expect(apiGet).not.toHaveBeenCalledWith(`${ROOT}/customer_sell_through/other-products`);
    fireEvent.click(screen.getByRole('button', { name: 'Show the list' }));
    fireEvent.click(await screen.findByText('pick OTHER'));
    expect(screen.getByTestId('srf-fill')).toBeDisabled();
  });
});
