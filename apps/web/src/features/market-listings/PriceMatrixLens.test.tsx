import { readFileSync } from 'node:fs';
import { join } from 'node:path';

import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { renderWithProviders } from '@/test-utils/renderWithProviders';
import { AUTH_ME_QUERY_KEY } from '@/features/shell/useCurrentUser';

import { PriceMatrixLens, productLabel } from './PriceMatrixLens';

vi.mock('next/navigation', () => ({
  usePathname: () => '/listing-capture',
}));

const DAY = 86_400_000;
const payload = vi.hoisted(() => ({ value: null as unknown }));
const viewer = { id: 'viewer-a', tenant_id: 'tenant-a', role: 'viewer' };

vi.mock('@/lib/api', () => ({
  apiGet: vi.fn(async (url: string) => {
    if (url === '/api/v1/auth/me') return viewer;
    if (url.startsWith('/api/v1/customers?')) {
      return { items: [
        { id: 1, customer_name: 'Customer A', customer_code: 'A' },
        { id: 2, customer_name: 'Customer B', customer_code: 'B' },
      ] };
    }
    return payload.value;
  }),
  apiPut: vi.fn(async () => undefined),
}));

function matrixPayload() {
  const now = Date.now();
  return {
    customers: [
      { id: 1, name: 'Customer A' },
      { id: 2, name: 'Customer B' },
    ],
    products: [
      {
        id: 10,
        sales_model_name: 'MODEL-X1',
        sku: 'SKU1',
        name: 'Phone',
        srp: null,
        srp_source: null,
        srp_reason: 'srp_source_pending',
      },
    ],
    cells: [
      {
        product_id: 10,
        customer_id: 1,
        price: 100,
        observed_at: new Date(now - 3 * DAY).toISOString(),
        listing_id: 5,
        listing_url: 'https://shop.example.test/p',
        in_stock: true,
        srp: null,
        srp_reason: 'srp_source_pending',
        promo: { name: 'Spring deal', window_start: '2026-11-01', window_end: '2026-11-30', promotion_type: 'Sell-Through PP' },
      },
      {
        product_id: 10,
        customer_id: 2,
        price: 90,
        observed_at: new Date(now - 20 * DAY).toISOString(),
        listing_id: 6,
        listing_url: null,
        in_stock: false,
        srp: null,
        srp_reason: 'srp_source_pending',
        promo: null,
      },
    ],
    summary: { product_count: 1, below_srp_count: null },
    srp_source: null,
  };
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.setQueryData(AUTH_ME_QUERY_KEY, viewer);
  return {
    client,
    ...renderWithProviders(
      <QueryClientProvider client={client}>
        <PriceMatrixLens />
      </QueryClientProvider>,
    ),
  };
}

function headers() {
  const table = screen.getByTestId('price-matrix-table');
  return Array.from(table.querySelectorAll('.ag-header-cell-text')).map((element) => element.textContent);
}

function openColumns() {
  fireEvent.click(screen.getByTestId('fact-columns-button-price-matrix'));
  return screen.findByTestId('fact-column-picker-price-matrix');
}

function columnToggle(id: string) {
  return within(screen.getByTestId(`master-column-toggle-${id}`)).getByRole('checkbox');
}

describe('PriceMatrixLens', () => {
  beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
    payload.value = matrixPayload();
  });

  it('renders the matrix on the shared AG Grid with sales model names and price ages', async () => {
    mount();
    const table = await screen.findByTestId('price-matrix-table');
    expect(table.querySelector('.ag-root-wrapper')).not.toBeNull();
    await waitFor(() => expect(screen.getByTestId('price-matrix-product-10')).toBeInTheDocument());
    expect(within(screen.getByTestId('price-matrix-product-10')).getByText('MODEL-X1')).toBeInTheDocument();
    expect(within(table).getByText('Customer A')).toBeInTheDocument();
    expect(screen.getByTestId('price-matrix-age-10-1')).toHaveTextContent('3 days ago');
    expect(screen.getByTestId('price-matrix-age-10-2')).toHaveTextContent('20 days ago');
    expect(screen.getByText('Out of stock')).toBeInTheDocument();
    expect(screen.getByText('Sell-Through PP')).toBeInTheDocument();
  });

  it('shows SRP as pending, never a number, while no SRP source is chosen', async () => {
    mount();
    await waitFor(() => expect(screen.getByTestId('price-matrix-srp-10')).toBeInTheDocument());
    expect(screen.getByTestId('price-matrix-srp-10')).toHaveTextContent('SRP source not yet chosen');
    expect(screen.queryByText('Below SRP')).toBeNull();
  });

  it('shows the Below SRP chip only on cells the API flags below_srp', async () => {
    const base = matrixPayload();
    payload.value = {
      ...base,
      cells: [
        { ...base.cells[0], srp: 120, srp_reason: null, below_srp: true },
        { ...base.cells[1], srp: 120, srp_reason: null, below_srp: false },
      ],
    };
    mount();
    await waitFor(() => expect(screen.getByTestId('price-matrix-age-10-1')).toBeInTheDocument());
    expect(screen.getAllByText('Below SRP')).toHaveLength(1);
  });

  it('shows no per-cell SRP line while no cell has an SRP from any source', async () => {
    mount();
    await waitFor(() => expect(screen.getByTestId('price-matrix-age-10-1')).toBeInTheDocument());
    expect(screen.queryByTestId('price-matrix-cell-srp-10-1')).toBeNull();
    expect(screen.queryByTestId('price-matrix-cell-srp-10-2')).toBeNull();
  });

  it('shows each cell SRP with the label of the source it came from', async () => {
    const base = matrixPayload();
    payload.value = {
      ...base,
      customers: [...base.customers, { id: 3, name: 'Customer C' }],
      products: [{ ...base.products[0], srp: null, srp_source: null, srp_reason: 'srp_varies_by_customer' }],
      cells: [
        { ...base.cells[0], srp: 120, srp_source: 'sell_out_price', srp_period: '2026-07-06', srp_reason: null, below_srp: true },
        { ...base.cells[1], srp: 1234.5, srp_source: 'lineup_price', srp_period: '2026-10-01', srp_reason: null },
        {
          ...base.cells[0],
          customer_id: 3,
          listing_id: 7,
          srp: 99,
          srp_source: 'website_off_promo_price',
          srp_reason: null,
          promo: null,
        },
      ],
      srp_source_order: ['sell_out_price', 'lineup_price', 'website_off_promo_price'],
    };
    mount();
    await waitFor(() => expect(screen.getByTestId('price-matrix-cell-srp-10-1')).toBeInTheDocument());
    // The sell-out and line-up labels carry the period the figure came from, formatted by the UI.
    expect(screen.getByTestId('price-matrix-cell-srp-10-1')).toHaveTextContent('SRP 120 · Sell-out · Jul 2026');
    expect(screen.getByTestId('price-matrix-cell-srp-10-2')).toHaveTextContent('SRP 1,234.5 · Line-up · Oct 2026');
    // The website tier has no period: just its label.
    expect(screen.getByTestId('price-matrix-cell-srp-10-3').textContent).toBe('SRP 99 · Website off-promo price');
    // The product-level column states that the customers' figures differ; the old pending text is gone.
    expect(screen.getByTestId('price-matrix-srp-10')).toHaveTextContent('Varies by customer');
    expect(screen.queryByText('SRP source not yet chosen')).toBeNull();
  });

  it('shows the source without a period when the API gives none or an unreadable one', async () => {
    const base = matrixPayload();
    payload.value = {
      ...base,
      cells: [
        { ...base.cells[0], srp: 120, srp_source: 'sell_out_price', srp_period: null, srp_reason: null },
        { ...base.cells[1], srp: 121, srp_source: 'lineup_price', srp_period: 'not-a-date', srp_reason: null },
      ],
    };
    mount();
    await waitFor(() => expect(screen.getByTestId('price-matrix-cell-srp-10-1')).toBeInTheDocument());
    expect(screen.getByTestId('price-matrix-cell-srp-10-1').textContent).toBe('SRP 120 · Sell-out');
    expect(screen.getByTestId('price-matrix-cell-srp-10-2').textContent).toBe('SRP 121 · Line-up');
  });

  it('shows the product SRP once when every customer agrees, and "No SRP" for a gap beside cells that have one', async () => {
    const base = matrixPayload();
    payload.value = {
      ...base,
      products: [{ ...base.products[0], srp: 120, srp_source: 'sell_out_price', srp_reason: null }],
      cells: [
        { ...base.cells[0], srp: 120, srp_source: 'sell_out_price', srp_reason: null },
        { ...base.cells[1], srp: null, srp_source: null, srp_reason: 'no_srp_for_product' },
      ],
    };
    mount();
    await waitFor(() => expect(screen.getByTestId('price-matrix-srp-10')).toBeInTheDocument());
    expect(screen.getByTestId('price-matrix-srp-10')).toHaveTextContent('120');
    expect(screen.getByTestId('price-matrix-cell-srp-10-2')).toHaveTextContent('No SRP');
  });

  it('has no "Cheapest at" figures', async () => {
    mount();
    await screen.findByTestId('price-matrix-table');
    expect(screen.queryByText(/cheapest at/i)).toBeNull();
  });

  it('shows an error state, not an empty matrix, when the API reports data_unavailable', async () => {
    payload.value = { ...matrixPayload(), data_unavailable: true };
    mount();
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('could not be loaded'));
    expect(screen.queryByTestId('price-matrix-table')).toBeNull();
  });

  it('keeps every customer column and puts customers with listings first', async () => {
    const base = matrixPayload();
    payload.value = { ...base, customers: [{ id: 3, name: 'Customer C' }, ...base.customers] };
    mount();
    await waitFor(() => expect(screen.getByText('Customer C')).toBeInTheDocument());
    expect(headers()).toEqual(['Product', 'Sales model', 'SRP', 'Customer A', 'Customer B', 'Customer C']);
  });

  it('sorts SRP by the amount, so 900 comes before 1,200', async () => {
    const base = matrixPayload();
    payload.value = {
      ...base,
      products: [
        { ...base.products[0], id: 2, sales_model_name: 'HIGH', srp: 1200, srp_reason: null },
        { ...base.products[0], id: 1, sales_model_name: 'LOW', srp: 900, srp_reason: null },
      ],
      cells: [],
      summary: { product_count: 2, below_srp_count: null },
    };
    mount();
    await screen.findByTestId('price-matrix-srp-2');
    fireEvent.click(screen.getByText('SRP'));
    await waitFor(() => {
      const ids = Array.from(document.querySelectorAll('[data-testid^="price-matrix-srp-"]')).map(
        (el) => el.getAttribute('data-testid'),
      );
      expect(ids).toEqual(['price-matrix-srp-1', 'price-matrix-srp-2']);
    });
  });

  it('puts prices first and lets the viewer show specs or hide any default column', async () => {
    const base = matrixPayload();
    payload.value = {
      ...base,
      products: [{ ...base.products[0], sales_model_name: 'MODEL-X1', specs: { ram: '16 GB', cpu: 'i7' } }],
    };
    const page = mount();
    expect(await screen.findByTestId('price-matrix-sales-model-10')).toHaveTextContent('MODEL-X1');
    expect(headers()).toEqual(['Product', 'Sales model', 'SRP', 'Customer A', 'Customer B']);
    expect(document.querySelector('.ag-floating-filter')).not.toBeNull();
    expect(screen.getByTestId('grid-find-price-matrix')).toBeInTheDocument();

    const picker = await openColumns();
    expect(columnToggle('product')).toBeChecked();
    expect(columnToggle('sales_model_name')).toBeChecked();
    expect(columnToggle('srp')).toBeChecked();
    expect(columnToggle('customer-1')).toBeChecked();
    expect(columnToggle('spec:cpu')).not.toBeChecked();
    fireEvent.click(columnToggle('product'));
    fireEvent.click(columnToggle('customer-1'));
    fireEvent.click(columnToggle('spec:cpu'));
    fireEvent.click(within(picker).getByRole('button', { name: 'Done' }));
    expect(await screen.findByTestId('price-matrix-spec-cpu-10')).toHaveTextContent('i7');
    expect(headers()).toEqual(['Sales model', 'SRP', 'Customer B', 'cpu']);
    expect(screen.queryByTestId('price-matrix-spec-ram-10')).not.toBeInTheDocument();

    page.unmount();
    mount();
    await screen.findByTestId('price-matrix-spec-cpu-10');
    expect(headers()).toEqual(['Sales model', 'SRP', 'Customer B', 'cpu']);

    await openColumns();
    fireEvent.click(screen.getByRole('button', { name: 'Reset all' }));
    await waitFor(() => expect(headers()).toEqual(['Product', 'Sales model', 'SRP', 'Customer A', 'Customer B']));
  });

  it('retains a hidden customer and visible spec as picker scope changes', async () => {
    const base = matrixPayload();
    payload.value = { ...base, products: [{ ...base.products[0], specs: { cpu: 'i7' } }] };
    mount();
    await screen.findByTestId('price-matrix-product-10');
    const picker = await openColumns();
    fireEvent.click(columnToggle('customer-2'));
    fireEvent.click(columnToggle('spec:cpu'));
    fireEvent.click(within(picker).getByRole('button', { name: 'Done' }));
    expect(await screen.findByTestId('price-matrix-spec-cpu-10')).toHaveTextContent('i7');

    payload.value = { ...base, customers: [base.customers[0]], cells: [base.cells[0]] };
    fireEvent.click(within(screen.getByTestId('price-matrix-customers-chip-2')).getByTestId('CancelIcon'));
    await waitFor(() => expect(headers()).toEqual(['Product', 'Sales model', 'SRP', 'Customer A']));
    const reduced = await openColumns();
    expect(screen.queryByTestId('master-column-toggle-customer-2')).not.toBeInTheDocument();
    expect(screen.queryByTestId('master-column-toggle-spec:cpu')).not.toBeInTheDocument();
    fireEvent.click(columnToggle('srp'));
    fireEvent.click(within(reduced).getByRole('button', { name: 'Done' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());

    fireEvent.click(await screen.findByRole('button', { name: 'Reporting default' }));
    await screen.findByTestId('price-matrix-spec-cpu-10');
    expect(headers()).toEqual(['Product', 'Sales model', 'Customer A', 'cpu']);
  });

  it('restores a named view and keeps the layout and views isolated by tenant and viewer', async () => {
    const page = mount();
    await screen.findByTestId('price-matrix-product-10');
    const picker = await openColumns();
    fireEvent.click(columnToggle('customer-2'));
    fireEvent.click(within(picker).getByRole('button', { name: 'Done' }));
    fireEvent.click(screen.getByTestId('grid-save-view-price-matrix'));
    const saveDialog = await screen.findByRole('dialog', { name: 'Save view' });
    fireEvent.change(within(saveDialog).getByRole('textbox', { name: 'Name' }), { target: { value: 'Account A only' } });
    fireEvent.click(within(saveDialog).getByRole('button', { name: 'Save' }));
    // The chip is committed with the price-matrix paint. Under a shard that
    // paint can miss findByRole's 1000ms default; alone this test passes in about 5s.
    const savedView = { timeout: 8000 };
    await screen.findByRole('button', { name: 'Account A only' }, savedView);

    const edit = await openColumns();
    fireEvent.click(columnToggle('customer-2'));
    fireEvent.click(within(edit).getByRole('button', { name: 'Done' }));
    await waitFor(() => expect(headers()).toContain('Customer B'), savedView);
    fireEvent.click(await screen.findByRole('button', { name: 'Account A only' }, savedView));
    await waitFor(() => expect(headers()).not.toContain('Customer B'), savedView);

    for (const otherViewer of [{ ...viewer, id: 'viewer-b' }, { ...viewer, tenant_id: 'tenant-b' }]) {
      act(() => page.client.setQueryData(AUTH_ME_QUERY_KEY, otherViewer));
      await waitFor(() => expect(headers()).toContain('Customer B'), savedView);
      expect(screen.queryByRole('button', { name: 'Account A only' })).not.toBeInTheDocument();
    }

    act(() => page.client.setQueryData(AUTH_ME_QUERY_KEY, viewer));
    await screen.findByRole('button', { name: 'Account A only' }, savedView);
    expect(headers()).not.toContain('Customer B');
  });

  it('labels a product by sales model name first', () => {
    expect(productLabel({ id: 1, sales_model_name: 'M', sku: 'S', name: 'N' })).toBe('M');
    expect(productLabel({ id: 1, sales_model_name: null, sku: 'S', name: 'N' })).toBe('S');
    expect(productLabel({ id: 7 })).toBe('Product 7');
  });

  it('has no hex or rgba colour literals in the component source', () => {
    const source = readFileSync(join(__dirname, 'PriceMatrixLens.tsx'), 'utf8');
    expect(source).not.toMatch(/rgba?\(/);
    expect(source).not.toMatch(/#[0-9a-fA-F]{3,8}\b/);
    expect(source).not.toMatch(/Cheapest at/i);
    expect(source).not.toMatch(/Products monitored/);
    expect(source).not.toMatch(/Prices below SRP/);
  });
});
