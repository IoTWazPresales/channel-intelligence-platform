import { fireEvent, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { renderWithProviders } from '@/test-utils/renderWithProviders';

import { ProductMasterGapWorklistView } from './ProductMasterGapWorklistView';

const apiGet = vi.hoisted(() => vi.fn());
const apiPost = vi.hoisted(() => vi.fn());

vi.mock('@/lib/api', () => ({
  apiGet,
  apiPost,
  safeDisplayError: (err: unknown) => (err instanceof Error ? err.message : 'error'),
}));

vi.mock('@/components/EnterpriseDataGrid', () => ({
  EnterpriseDataGrid: ({
    rowData,
    columnDefs,
    gridOptions,
  }: {
    rowData: Array<{ row_id?: string; token: string }>;
    columnDefs: Array<{ field?: string; cellRenderer?: (p: { data: unknown }) => ReactNode }>;
    gridOptions: { getRowId: (p: { data: { row_id?: string; token: string } }) => string };
  }) => (
    <div data-testid="grid">
      {rowData.map((row) => {
        const id = gridOptions.getRowId({ data: row });
        return (
          <span data-testid="row-id" key={id}>
            {id}
          </span>
        );
      })}
      {rowData.map((row) => (
        <span data-testid="row-status" key={gridOptions.getRowId({ data: row })}>
          {columnDefs.find((c) => c.field === 'status')?.cellRenderer?.({ data: row })}
        </span>
      ))}
    </div>
  ),
}));

const rows = [
  {
    token: '4711081059875',
    row_id: 'cst:default:12:1712:1',
    scope_key: 'abc:4711081059875',
    sources: ['cst'],
    status: 'ignored' as const,
    resolution_statuses: ['ignore_no_catalogue'],
    occurrence_count: 2,
    quantity_impact: 3,
    staging_line_count: 2,
    staging_units: 3,
    actionable: true,
    candidate_id: 1,
    identifier_type: 'barcode',
    customer_label: 'Fixture A',
    sample_identifiers: '4711081059875',
    first_seen: null,
    last_seen: null,
    affected_job_ids: [1712],
    deep_link: { href: '/admin/imports?job=1712', label: 'CST steward' },
  },
  {
    token: '4711081059875',
    row_id: 'cst:default:11:1715:2',
    scope_key: 'def:4711081059875',
    sources: ['cst'],
    status: 'needs_review' as const,
    resolution_statuses: ['needs_review'],
    occurrence_count: 1,
    quantity_impact: 1,
    staging_line_count: 1,
    staging_units: 1,
    actionable: true,
    candidate_id: 2,
    identifier_type: 'barcode',
    customer_label: 'Fixture B',
    sample_identifiers: '4711081059875',
    first_seen: null,
    last_seen: null,
    affected_job_ids: [1715],
    deep_link: { href: '/admin/imports?job=1715', label: 'CST steward' },
  },
];

describe('ProductMasterGapWorklistView', () => {
  beforeEach(() => {
    apiGet.mockReset();
    apiPost.mockReset();
    apiGet.mockResolvedValue({ rows, total: rows.length, truncated: false, data_unavailable: false });
  });

  function renderView() {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return renderWithProviders(
      <QueryClientProvider client={client}>
        <ProductMasterGapWorklistView />
      </QueryClientProvider>,
    );
  }

  it('keeps one row id per customer and job when the token is the same', async () => {
    renderView();
    const ids = await screen.findAllByTestId('row-id');
    expect(ids.map((node) => node.textContent)).toEqual(['cst:default:12:1712:1', 'cst:default:11:1715:2']);
    expect(screen.getByTestId('pmg-summary')).toHaveTextContent('2 catalogue gaps');
  });

  it('shows a matched row as information, not as unresolved work', async () => {
    const note = { ...rows[0], row_id: 'note', status: 'matched', category: 'warning', actionable: false };
    apiGet.mockResolvedValue({
      rows: [note, { ...rows[1], status: 'unresolved' }],
      total: 2,
      truncated: false,
      data_unavailable: false,
    });
    renderView();
    const [matched, open] = await screen.findAllByTestId('row-status');
    expect(matched).toHaveTextContent('matched');
    expect(matched.querySelector('.MuiChip-colorInfo')).not.toBeNull();
    expect(open.querySelector('.MuiChip-colorWarning')).not.toBeNull();
    expect(screen.getByTestId('pmg-summary')).toHaveTextContent('1 catalogue gap');
  });

  it('shows scanned N of M and continues from the cursor', async () => {
    apiPost.mockResolvedValueOnce({
      matched_count: 1,
      scanned_tokens: 1,
      scanned_through: 1,
      total_tokens: 3,
      next_cursor: 'NEXT',
      truncated: true,
    });
    renderView();
    fireEvent.click(await screen.findByTestId('pmg-scan'));
    expect(await screen.findByTestId('pmg-banner')).toHaveTextContent('scanned 1 of 3');
    fireEvent.click(screen.getByTestId('pmg-scan-continue'));
    await waitFor(() => {
      expect(apiPost).toHaveBeenLastCalledWith('/api/v1/product-master-gaps/scan?after_token=NEXT');
    });
  });
});
