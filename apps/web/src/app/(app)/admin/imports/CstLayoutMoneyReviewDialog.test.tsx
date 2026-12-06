import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { renderWithProviders } from '@/test-utils/renderWithProviders';

import { CstLayoutMoneyReviewDialog, type MoneyReview } from './CstLayoutMoneyReviewDialog';

vi.mock('@/lib/api', () => ({
  apiGet: vi.fn(),
  apiPatch: vi.fn(),
  safeDisplayError: (e: unknown) => (e instanceof Error ? e.message : String(e)),
}));

import { apiGet, apiPatch } from '@/lib/api';

const apiGetMock = vi.mocked(apiGet);
const apiPatchMock = vi.mocked(apiPatch);

const FIELDS: [string, string][] = [
  ['unit_cost', 'Unit cost'],
  ['unit_sell_price', 'Unit selling price'],
  ['unit_promo_price', 'Unit promo price'],
  ['total_cost_amount', 'Total cost'],
  ['total_sell_amount', 'Total revenue'],
  ['total_soh_value', 'Inventory value (on hand)'],
  ['unit_mac', 'Unit MAC'],
];
const TARGETS = FIELDS.flatMap(([field, label]) =>
  (['ex_vat', 'inc_vat'] as const).map((basis) => ({
    value: `${field}_${basis}`,
    label: `${label} ${basis === 'ex_vat' ? 'ex VAT' : 'incl VAT'}`,
    group: 'money',
    field,
    field_label: label,
    basis,
  })),
);

const REVIEW: MoneyReview = {
  targets: TARGETS,
  money_column_count: 2,
  layouts_with_money: 1,
  layouts: [
    {
      layout_id: 10,
      layout_name: 'ASUS SALES layout',
      customer_id: 20,
      customer_name: 'Takealot',
      customer_vat_basis: 'inc_vat',
      report_structure_type: 'flat',
      is_hidden: false,
      money_columns: [
        {
          column: 'Selling Price (Ex. Vat)',
          stored_target: 'unit_sell_price',
          target: 'unit_sell_price_inc_vat',
          target_label: 'Unit selling price incl VAT',
          carried_over: true,
        },
        {
          column: 'Products Weighted Average Cost Price',
          stored_target: 'unit_mac',
          target: 'unit_mac_inc_vat',
          target_label: 'Unit MAC incl VAT',
          carried_over: true,
        },
      ],
      unmapped_headers: ['promo price'],
    },
  ],
};

function renderDialog() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return {
    user: userEvent.setup(),
    ...renderWithProviders(
      <QueryClientProvider client={qc}>
        <CstLayoutMoneyReviewDialog open onClose={vi.fn()} canWrite />
      </QueryClientProvider>,
    ),
  };
}

describe('CstLayoutMoneyReviewDialog', () => {
  beforeEach(() => {
    apiGetMock.mockReset();
    apiPatchMock.mockReset();
    apiGetMock.mockResolvedValue(REVIEW);
    apiPatchMock.mockResolvedValue({});
  });

  it('lists each money column with its carried-over target', async () => {
    renderDialog();
    expect(await screen.findByTestId('cst-money-review-count')).toHaveTextContent('2 money columns across 1 layouts');
    const row = screen.getByTestId('money-review-10-Selling Price (Ex. Vat)');
    expect(within(row).getByText('Carried over')).toBeInTheDocument();
    expect(within(row).getByTestId('money-review-10-Selling Price (Ex. Vat)-inc')).toHaveAttribute('aria-pressed', 'true');
  });

  it('switches a column to ex VAT, maps the promo column and saves every money column', async () => {
    const { user } = renderDialog();
    await screen.findByTestId('money-review-layout-10');
    await user.click(screen.getByTestId('money-review-10-Selling Price (Ex. Vat)-ex'));

    const add = screen.getByTestId('money-review-add-10');
    await user.click(within(add).getByRole('combobox', { name: 'Column' }));
    await user.click(await screen.findByRole('option', { name: 'promo price' }));
    await user.click(within(add).getByRole('button', { name: 'incl VAT' }));
    await user.click(within(add).getByRole('button', { name: 'Add' }));

    await user.click(screen.getByTestId('money-review-save-10'));
    await waitFor(() =>
      expect(apiPatchMock).toHaveBeenCalledWith('/api/v1/imports/cst/layouts/10', {
        money_mapping: {
          'Selling Price (Ex. Vat)': 'unit_sell_price_ex_vat',
          'Products Weighted Average Cost Price': 'unit_mac_inc_vat',
          'promo price': 'unit_promo_price_inc_vat',
        },
      }),
    );
  });
});
