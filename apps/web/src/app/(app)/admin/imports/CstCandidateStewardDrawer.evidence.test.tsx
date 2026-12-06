import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { renderWithProviders } from '@/test-utils/renderWithProviders';

import { CstCandidateStewardDrawer } from './CstCandidateStewardDrawer';
import type { CstCandidateEvidence, CstMappingCandidate } from './cstImportSteward.config';

vi.mock('@/lib/api', () => ({
  apiGet: vi.fn(),
  safeDisplayError: (e: unknown) => (e instanceof Error ? e.message : String(e)),
}));

import { apiGet } from '@/lib/api';

const apiGetMock = vi.mocked(apiGet);

const CANDIDATE: CstMappingCandidate = {
  id: 5,
  import_job_id: 9,
  entity_type: 'cst_product_token',
  normalized_key: 'x515ma-c42g0w-3yr-sn',
  row_count: 4,
  total_units: 12,
  sample_raw_values: ['X515MA-C42G0W-3YR-SN'],
  status: 'needs_review',
  suggestions: [
    {
      dim_id: 21,
      label: 'X515MA-C42G0W',
      score: 0.6,
      reason: 'catalogue_prefix:sales_model_name',
      matched_identifier: 'x515ma-c42g0w',
      leftover: '-3yr-sn',
    },
  ],
  context: null,
};

const EVIDENCE: CstCandidateEvidence = {
  candidate_id: 5,
  token: 'x515ma-c42g0w-3yr-sn',
  customer_id: 20,
  customer_name: 'Takealot',
  period_from: '2025-09-01',
  period_to: '2025-09-29',
  match: {
    reason: 'catalogue_prefix:sales_model_name',
    matched_identifier: 'x515ma-c42g0w',
    matched_field: 'sales_model_name',
    leftover: '-3yr-sn',
    score: 0.6,
  },
  products: [
    {
      product_id: 21,
      sku: '90NB0TY1-M00020',
      part_number: '90NB0TY1-M00020',
      sales_model_name: 'X515MA-C42G0W',
      ean: '4711081234567',
      lifecycle_status: 'published',
      suggested: true,
      shipments: { by_month: { '2025-02': 40, '2025-03': 10 }, first: '2025-02-10', last: '2025-03-05', total_units: 50 },
      current_in_period: true,
      current_reason: 'launched before and not retired before the rows',
    },
    {
      product_id: 22,
      sku: '90NB0TY1-M00030',
      sales_model_name: 'X515MA-C42G0W',
      lifecycle_status: 'published',
      suggested: false,
      shipments: { by_month: {}, first: null, last: null, total_units: 0 },
      current_in_period: false,
      current_reason: 'launched 2026-05-01, after the rows',
    },
  ],
};

function renderDrawer(onResolve = vi.fn(async () => undefined)) {
  return {
    user: userEvent.setup(),
    onResolve,
    ...renderWithProviders(
      <CstCandidateStewardDrawer
        candidate={CANDIDATE}
        entity="product"
        customerId={20}
        onClose={vi.fn()}
        onResolve={onResolve}
        onIgnore={vi.fn(async () => undefined)}
      />,
    ),
  };
}

describe('CstCandidateStewardDrawer: DSI-level map screen (Warren 2026-12-04)', () => {
  beforeEach(() => {
    apiGetMock.mockReset();
    apiGetMock.mockImplementation(async (path: string) =>
      path.includes('/evidence') ? EVIDENCE : ({ items: [] } as never),
    );
  });

  it('shows the match reason and the leftover', async () => {
    renderDrawer();
    expect(await screen.findByTestId('cst-import-match-reason')).toHaveTextContent(
      'Product Master identifier at the start of the token (sales model)',
    );
    expect(screen.getByTestId('cst-import-match-leftover')).toHaveTextContent('Left over: -3yr-sn');
    expect(apiGetMock).toHaveBeenCalledWith('/api/v1/imports/jobs/9/cst-candidates/5/evidence', expect.anything());
  });

  it('lists each candidate with SKU, part number, sales model, barcode, product ID and lifecycle', async () => {
    renderDrawer();
    const table = await screen.findByTestId('dsi-eligible-product-table');
    expect(within(table).getByText('Barcode')).toBeInTheDocument();
    const row = within(table).getByText('90NB0TY1-M00020').closest('tr') as HTMLElement;
    expect(row).toHaveTextContent('21');
    expect(row).toHaveTextContent('90NB0TY1-M00020 · X515MA-C42G0W');
    expect(row).toHaveTextContent('4711081234567');
    expect(row).toHaveTextContent('published');
  });

  it("shows this customer's shipments by month, first and last, and whether each was current", async () => {
    renderDrawer();
    const shipped = await screen.findByTestId('cst-import-evidence-21');
    expect(shipped).toHaveTextContent('2025-02: 40 · 2025-03: 10');
    expect(shipped).toHaveTextContent('2025-02-10');
    expect(shipped).toHaveTextContent('2025-03-05');
    expect(shipped).toHaveTextContent('Current');
    const other = screen.getByTestId('cst-import-evidence-22');
    expect(other).toHaveTextContent('No shipments to Takealot');
    expect(other).toHaveTextContent('Not current');
  });

  it('maps the product picked in the candidate list', async () => {
    const { user, onResolve } = renderDrawer();
    const table = await screen.findByTestId('dsi-eligible-product-table');
    await user.click(within(table).getByText('90NB0TY1-M00030'));
    await user.click(screen.getByTestId('cst-import-map-picked'));
    await waitFor(() => expect(onResolve).toHaveBeenCalledWith(22));
  });
});
