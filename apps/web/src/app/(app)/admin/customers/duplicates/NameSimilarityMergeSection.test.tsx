import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { renderWithProviders } from '@/test-utils/renderWithProviders';

import { MERGE_RESULT_UNKNOWN, mergeTaskPoll } from './mergeTaskPoll';
import { NameSimilarityMergeSection } from './NameSimilarityMergeSection';

const apiGet = vi.fn();
const apiPost = vi.fn();

vi.mock('@/lib/api', () => ({
  apiGet: (...a: unknown[]) => apiGet(...a),
  apiPost: (...a: unknown[]) => apiPost(...a),
}));

const group = {
  similarity_key: 'compact:kappa',
  member_count: 2,
  members: [
    {
      id: 1,
      customer_code: 'TMP-KAPPA-1',
      customer_name: 'Kappa Trading',
      customer_status: 'unverified',
      created_at: '2026-01-02T00:00:00Z',
      survivor_hint: false,
      reference_counts: [{ label: 'Sell-out', count: 3 }],
    },
    {
      id: 2,
      customer_code: 'CUST-KAPPA-2',
      customer_name: 'Kappa Trading Desk',
      customer_status: 'active',
      created_at: '2024-06-01T00:00:00Z',
      survivor_hint: true,
      reference_counts: [],
    },
  ],
};

const blockedPreview = {
  blocked: true,
  loser_plans: [
    {
      customer_id: 1,
      customer_name: 'Kappa Trading',
      fk_breakdown: [{ label: 'Sell-out', count: 3 }],
      key_collisions: [
        {
          table: 'fact_customer_sales',
          column: 'customer_id',
          unique_key: 'uq_example',
          rows: 2,
          reason: '2 row(s) in fact_customer_sales already exist for the keeper with the same product_id.',
        },
      ],
    },
  ],
  alias_seal_plan: { alias_seal_minted: [], alias_seal_conflicts: [] },
};

const openPreview = {
  blocked: false,
  loser_plans: [
    {
      customer_id: 1,
      customer_name: 'Kappa Trading',
      fk_breakdown: [{ label: 'Sell-out', count: 3 }],
    },
  ],
  alias_seal_plan: { alias_seal_minted: [{}], alias_seal_conflicts: [] },
};

function renderSection() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return renderWithProviders(
    <QueryClientProvider client={qc}>
      <NameSimilarityMergeSection page={1} pageSize={25} onPageChange={() => undefined} onPageSizeChange={() => undefined} />
    </QueryClientProvider>
  );
}

async function openDialog() {
  renderSection();
  fireEvent.click(await screen.findByTestId('merge-group-compact:kappa'));
  const dialog = await screen.findByRole('dialog');
  fireEvent.change(within(dialog).getByLabelText(/Audit note/), { target: { value: 'same desk' } });
  return dialog;
}

describe('NameSimilarityMergeSection', () => {
  beforeEach(() => {
    mergeTaskPoll.attempts = 120;
    mergeTaskPoll.intervalMs = 1500;
    apiGet.mockReset();
    apiPost.mockReset();
    apiGet.mockResolvedValue({ items: [group], page: 1, page_size: 25, total: 1, customers_scanned: 12 });
  });

  it('shows a blocked preview and disables Confirm merge', async () => {
    apiPost.mockResolvedValue(blockedPreview);
    const dialog = await openDialog();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Preview FK repoint' }));
    expect(await within(dialog).findByTestId('merge-blocked')).toHaveTextContent(
      'Kappa Trading: 2 row(s) in fact_customer_sales already exist for the keeper with the same product_id.'
    );
    expect(within(dialog).getByRole('button', { name: 'Confirm merge' })).toBeDisabled();
  });

  it('keeps a failed confirm in the dialog', async () => {
    apiPost.mockImplementation(async (url: string) =>
      String(url).endsWith('merge-preview') ? openPreview : { task_id: 't-fail', async_poll: true }
    );
    apiGet.mockImplementation(async (url: string) =>
      String(url).includes('merge-task')
        ? { state: 'FAILURE', error: 'grain already exists' }
        : { items: [group], page: 1, page_size: 25, total: 1, customers_scanned: 12 }
    );
    const dialog = await openDialog();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Preview FK repoint' }));
    expect(await within(dialog).findByTestId('merge-preview-json')).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm merge' }));
    expect(await within(dialog).findByTestId('merge-confirm-error')).toHaveTextContent(
      'The merge did not run, nothing changed. grain already exists'
    );
    expect(screen.getByRole('dialog')).toBeInTheDocument();
  });

  it('disables Confirm merge all when the page preview is blocked', async () => {
    apiPost.mockResolvedValue({ blocked: true, blocked_group_keys: ['compact:kappa'] });
    renderSection();
    fireEvent.click(await screen.findByRole('button', { name: 'Bulk merge this page (1)' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.change(within(dialog).getByLabelText(/Audit note/), { target: { value: 'same desk' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Preview aggregate' }));
    expect(await within(dialog).findByTestId('bulk-merge-blocked')).toHaveTextContent('compact:kappa');
    expect(within(dialog).getByRole('button', { name: 'Confirm merge all' })).toBeDisabled();
  });

  it('says the result is unknown when the merge task does not finish', async () => {
    mergeTaskPoll.attempts = 1;
    mergeTaskPoll.intervalMs = 0;
    apiPost.mockImplementation(async (url: string) =>
      String(url).endsWith('merge-preview') ? openPreview : { task_id: 't-wait', async_poll: true }
    );
    apiGet.mockImplementation(async (url: string) =>
      String(url).includes('merge-task')
        ? { state: 'PENDING' }
        : { items: [group], page: 1, page_size: 25, total: 1, customers_scanned: 12 }
    );
    const dialog = await openDialog();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Preview FK repoint' }));
    expect(await within(dialog).findByTestId('merge-preview-json')).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm merge' }));
    expect(await within(dialog).findByTestId('merge-confirm-unknown')).toHaveTextContent(MERGE_RESULT_UNKNOWN);
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(screen.queryByText(/nothing changed/)).not.toBeInTheDocument();
  });

  it('says the result is unknown when the status check fails', async () => {
    apiPost.mockImplementation(async (url: string) =>
      String(url).endsWith('merge-preview') ? openPreview : { task_id: 't-wait', async_poll: true }
    );
    apiGet.mockImplementation(async (url: string) => {
      if (String(url).includes('merge-task')) throw new Error('network down');
      return { items: [group], page: 1, page_size: 25, total: 1, customers_scanned: 12 };
    });
    const dialog = await openDialog();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Preview FK repoint' }));
    expect(await within(dialog).findByTestId('merge-preview-json')).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm merge' }));
    expect(await within(dialog).findByTestId('merge-confirm-unknown')).toHaveTextContent(MERGE_RESULT_UNKNOWN);
    expect(screen.queryByText(/nothing changed/)).not.toBeInTheDocument();
  });
});
