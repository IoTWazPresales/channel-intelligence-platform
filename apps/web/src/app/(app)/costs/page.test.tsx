import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import type { ReactElement } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { PlannerDefaultsMaintenance } from '@/features/commercial-planner/PlannerDefaultsMaintenance';
import { VALUES, showValue, type UploadPreview } from '@/features/commercial-planner/quarterValues';
import { LineupValuesDialog } from '@/features/lineup/LineupValuesDialog';
import { renderWithProviders } from '@/test-utils/renderWithProviders';

import CostsPage from './page';

const edge = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  patch: vi.fn(),
  delete: vi.fn(),
  postForm: vi.fn(),
  download: vi.fn(),
}));
const search = vi.hoisted(() => ({ value: '' }));

vi.mock('next/navigation', async (original) => ({
  ...(await original<typeof import('next/navigation')>()),
  useSearchParams: () => new URLSearchParams(search.value),
}));
vi.mock('@/lib/api', () => ({
  apiGet: edge.get,
  apiPost: edge.post,
  apiPatch: edge.patch,
  apiDelete: edge.delete,
  apiPostFormData: edge.postForm,
  apiDownloadBlob: edge.download,
}));

const north = { customer_id: 7, customer_name: 'North Stores', products: 40, missing: 12 };
const south = { customer_id: 8, customer_name: 'South Stores', products: 61, missing: 0 };
const quarters = {
  quarters: [
    { period_label: '2026Q3', products: 77, missing: 77, customers: [north] },
    { period_label: '2026Q2', products: 101, missing: 85, customers: [north, south] },
    { period_label: '2025Q1', products: 58, missing: 0, customers: [south] },
  ],
};
const undated = {
  id: 5,
  product_id: 1,
  product_sku: 'SKU-1',
  product_name: 'One',
  period_label: null,
  customer_id: null,
  customer_name: null,
  controlled_cost_amount: 100,
  controlled_cost_currency_code: 'USD',
  landed_cost_amount: null,
  vat_rate_pct: 0.15,
  fx_plan_currency_per_cost_currency: 18.61,
  reserve_total_pct: 0.1,
  promo_reserve_split_pct: null,
};

function preview(over: Partial<UploadPreview> = {}): UploadPreview {
  const row = { product_id: 1, product_name: null, changes: [], messages: [] };
  return {
    period_label: '2026Q3',
    customer_id: null,
    customer_name: null,
    error: null,
    fingerprint: 'abc',
    rows: [
      {
        ...row,
        row: 2,
        status: 'changed',
        sku: 'SKU-1',
        changes: [
          { field: 'controlled_cost_amount', name: 'PM cost', old: 300, old_from: 'quarter', new: 310, currency: 'USD', old_currency: 'USD' },
          { field: 'reserve_total_pct', name: 'reserve', old: null, old_from: null, new: 0.125, currency: null, old_currency: null },
        ],
      },
      { ...row, row: 3, status: 'rejected', sku: 'SKU-2', messages: ['PM cost must be a number above 0.'] },
      { ...row, row: 4, status: 'empty', sku: 'SKU-3' },
    ],
    summary: { new: 0, changed: 1, unchanged: 0, empty: 1, rejected: 1, to_save: 1 },
    ...over,
  };
}

const clients: QueryClient[] = [];
function renderPage(element: ReactElement = <CostsPage />) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: Infinity }, mutations: { retry: false } },
  });
  clients.push(qc);
  renderWithProviders(<QueryClientProvider client={qc}>{element}</QueryClientProvider>);
  return qc;
}

function upload(name = 'costs.xlsx') {
  const file = new File(['x'], name);
  fireEvent.change(screen.getByLabelText('Cost and reserve file'), { target: { files: [file] } });
  return file;
}
const formOf = (call: number) => edge.postForm.mock.calls[call][1] as FormData;

describe('Costs page', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    search.value = '';
    edge.get.mockImplementation(async (path: string) => {
      if (path === `${VALUES}/quarters`) return quarters;
      if (path.startsWith(`${VALUES}/uploads`))
        return {
          uploads: [
            { period_label: '2026Q3', customer_name: null, saved_at: '2026-07-01T08:00:00Z', saved_by: 'Planner', source_file: 'june.xlsx', products: 77, in_use: 60 },
          ],
        };
      return [];
    });
    edge.postForm.mockImplementation(async (path: string) => (path.endsWith('import-preview') ? preview() : { saved: 1 }));
  });
  afterEach(() => {
    cleanup();
    for (const client of clients.splice(0)) client.clear();
  });

  it('shows old and new values first, and saves only after the button', async () => {
    renderPage();
    expect(await screen.findByTestId('quarter-values-count')).toHaveTextContent('77 of 77 line-up products');
    const file = upload();
    const checked = await screen.findByTestId('quarter-values-preview');
    expect(checked).toHaveTextContent('nothing is saved yet');
    expect(checked).toHaveTextContent('PM cost: 300 USD → 310 USD');
    expect(checked).toHaveTextContent('reserve: not known → 12.5%');
    expect(checked).toHaveTextContent('Row 3: PM cost must be a number above 0.');
    expect(checked).toHaveTextContent('1 rejected row is not saved');
    expect(checked).not.toHaveTextContent('SKU-3');
    fireEvent.click(within(checked).getByRole('button', { name: 'Not filled in 1' }));
    expect(checked).toHaveTextContent('SKU-3');
    expect(edge.postForm).toHaveBeenCalledTimes(1);
    expect(formOf(0).get('period_label')).toBe('2026Q3');
    expect(formOf(0).get('customer_id')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Save 1 product for all customers, 2026Q3' }));
    expect(await screen.findByTestId('quarter-values-saved')).toHaveTextContent('Saved 1 product for all customers, 2026Q3.');
    expect(edge.postForm.mock.calls[1][0]).toBe(`${VALUES}/import-apply`);
    expect(formOf(1).get('fingerprint')).toBe('abc');
    expect(formOf(1).get('file')).toBe(file);
    expect(screen.queryByTestId('quarter-values-preview')).not.toBeInTheDocument();
  });

  it('opens on the quarter and customer of the link and downloads their file', async () => {
    search.value = 'quarter=2026Q2&customer=7';
    renderPage();
    expect(await screen.findByTestId('quarter-values-count')).toHaveTextContent('12 of 40 line-up products');
    fireEvent.click(screen.getByTestId('quarter-values-download'));
    await waitFor(() =>
      expect(edge.download).toHaveBeenCalledWith(
        `${VALUES}/quarter-file?period_label=2026Q2&products=missing&customer_id=7`,
        'costs_and_reserves_2026Q2_North Stores_missing.xlsx',
      ),
    );
    upload();
    await waitFor(() => expect(formOf(0).get('customer_id')).toBe('7'));
  });

  it('has nothing missing to download for a complete or unknown quarter', async () => {
    search.value = 'quarter=2025Q1';
    renderPage();
    expect(await screen.findByTestId('quarter-values-count')).toHaveTextContent('All 58 line-up products have their values');
    expect(screen.getByTestId('quarter-values-download')).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Download all products' })).toBeEnabled();
    cleanup();
    search.value = 'quarter=2027Q1';
    renderPage();
    expect(await screen.findByTestId('quarter-values-count')).toHaveTextContent('No line-up for 2027Q1. Choose another quarter.');
    expect(screen.getByTestId('quarter-values-upload')).toBeDisabled();
  });

  it('refuses a file for another quarter and offers no save', async () => {
    edge.postForm.mockResolvedValue(preview({ error: 'This file is for 2026Q2. You chose 2026Q3.', rows: [], fingerprint: null }));
    renderPage();
    await screen.findByTestId('quarter-values-count');
    upload();
    expect(await screen.findByTestId('quarter-values-refused')).toHaveTextContent('This file is for 2026Q2');
    expect(screen.queryByTestId('quarter-values-save')).not.toBeInTheDocument();
  });

  it('checks the file again when someone else saved in between', async () => {
    renderPage();
    await screen.findByTestId('quarter-values-count');
    upload();
    await screen.findByTestId('quarter-values-preview');
    edge.postForm.mockRejectedValueOnce(new Error('The values changed after this preview.'));
    fireEvent.click(screen.getByTestId('quarter-values-save'));
    fireEvent.click(await screen.findByRole('button', { name: 'Check again' }));
    await waitFor(() => expect(edge.postForm).toHaveBeenCalledTimes(3));
    expect(edge.postForm.mock.calls[2][0]).toBe(`${VALUES}/import-preview`);
  });

  it('says who saved the quarter, when and from which file', async () => {
    renderPage();
    expect(await screen.findByTestId('quarter-values-history')).toHaveTextContent(
      /Planner: june\.xlsx for all customers\. 77 products, 60 still in use\./,
    );
  });

  it('says when the quarters could not be loaded', async () => {
    edge.get.mockRejectedValue(new Error('boom'));
    renderPage();
    expect(await screen.findByText('The line-up quarters could not be loaded.')).toBeInTheDocument();
  });

  it('saves for the whole quarter from a line-up unless its customer is chosen', async () => {
    renderPage(<LineupValuesDialog customerId={7} periodStart="2026-04-01" onClose={() => undefined} />);
    expect(await screen.findByTestId('quarter-values-count')).toHaveTextContent('85 of 101');
    fireEvent.mouseDown(screen.getByRole('combobox', { name: /Save for/ }));
    expect(screen.getAllByRole('option').map((o) => o.textContent)).toEqual(['The whole quarter', 'Only North Stores']);
    fireEvent.click(screen.getByRole('option', { name: 'Only North Stores' }));
    expect(screen.getByTestId('quarter-values-count')).toHaveTextContent('12 of 40');
  });

  it('keeps values without a quarter and saves an edit for a chosen quarter, with nothing guessed', async () => {
    edge.get.mockImplementation(async (path: string) => (path.startsWith(`${VALUES}?`) ? [undated] : []));
    renderPage(<PlannerDefaultsMaintenance />);
    expect(await screen.findByText('No quarter')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Add for a quarter' })).toHaveAttribute('href', '/costs');
    fireEvent.click(screen.getByRole('button', { name: 'Set for a quarter' }));
    const save = screen.getByRole('button', { name: 'Save' });
    expect(save).toBeDisabled();
    expect(screen.getByLabelText('Promotion share of the reserve %')).toHaveValue('');
    fireEvent.mouseDown(screen.getByRole('combobox', { name: 'Quarter' }));
    const [first] = screen.getAllByRole('option');
    fireEvent.click(first);
    fireEvent.change(screen.getByLabelText('Reserve %'), { target: { value: '12,5' } });
    edge.post.mockResolvedValue(undated);
    fireEvent.click(save);
    await waitFor(() => expect(edge.post).toHaveBeenCalledTimes(1));
    expect(edge.post.mock.calls[0][1]).toMatchObject({
      product_id: 1,
      period_label: first.textContent,
      reserve_total_pct: 0.125,
      promo_reserve_split_pct: null,
    });
  });
});

describe('showValue', () => {
  it('never shows an unknown value as 0', () => {
    expect(showValue('reserve_total_pct', null)).toBe('not known');
    expect(showValue('reserve_total_pct', 0)).toBe('0%');
    expect(showValue('controlled_cost_amount', 300.5, 'USD')).toBe('300.5 USD');
  });
});
