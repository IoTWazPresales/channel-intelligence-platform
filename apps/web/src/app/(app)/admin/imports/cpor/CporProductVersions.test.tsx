import { describe, expect, it, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactElement } from 'react';

import { apiPost } from '@/lib/api';
import { CporVersionBar } from './CporProductVersions';
import type { CporHistoricalSummary, CporVersionGroup } from './cporHistoricalSteward.config';

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  apiGet: vi.fn(),
  apiPost: vi.fn(),
}));

const JOB = '/api/v1/cpor/historical-import/jobs/42/product-versions';

const group = (over: Partial<CporVersionGroup>): CporVersionGroup => ({
  id: -1, candidate_id: 7, token: 'MODEL-A', product_id: 11, label: 'Version one', level: 'medium',
  row_count: 2, line_ids: [1, 2], case_codes: ['C1'], customer_count: 1, from: '2025-10-06', to: '2025-11-02',
  reason: 'The distributor sold this customer 300 units in Sep 2025; the other version none.', reason_count: 1,
  ...over,
});

const summary = (over: Partial<CporHistoricalSummary> = {}): CporHistoricalSummary => ({
  id: 42, stage: 'validated', status: 'completed', file_name: 'x.xlsx', staging_count: 9,
  unresolved_counts: { product: 1 }, cases_ready: 0, cases_blocked: 1,
  version_levels: {
    high: { rows: 4, cases: 2, groups: 1 }, medium: { rows: 5, cases: 3, groups: 2 }, low: { rows: 1, cases: 1, groups: 1 },
  },
  candidate_snapshot: null, // a large job
  medium_versions: [
    group({}),
    group({ id: -2, product_id: 22, label: 'Version two', line_ids: [3, 4, 5], row_count: 3 }),
  ],
  ...over,
});

function wrap(ui: ReactElement) {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{ui}</QueryClientProvider>
  );
}

describe('CPOR product versions', () => {
  beforeEach(() => vi.clearAllMocks());

  it('ticks every medium group, and confirms exactly the ticked rows', async () => {
    const user = userEvent.setup();
    vi.mocked(apiPost).mockResolvedValue({ updated: 2 });
    const onChanged = vi.fn();
    wrap(<CporVersionBar importJobId={42} summary={summary()} busy={false} onChanged={onChanged} />);
    expect(screen.getByTestId('cpor-version-level-high')).toHaveTextContent('High: 4 rows in 2 cases');
    await user.click(screen.getByTestId('cpor-version-review-medium'));
    const boxes = within(screen.getByTestId('cpor-version-dialog')).getAllByRole('checkbox');
    expect(boxes).toHaveLength(2);
    boxes.forEach((b) => expect(b).toBeChecked());
    expect(screen.getAllByText(/300 units in Sep 2025/)).toHaveLength(2);
    await user.click(screen.getByLabelText('Confirm MODEL-A as Version two, 3 rows'));
    await user.click(screen.getByText('Confirm 2 rows'));
    await waitFor(() => expect(apiPost).toHaveBeenCalledWith(`${JOB}/choose`, {
      choices: [{ token: 'MODEL-A', product_id: 11, line_ids: [1, 2] }], confirm: true,
    }));
    expect(await screen.findByText('2 rows matched.')).toBeInTheDocument();
    expect(onChanged).toHaveBeenCalledWith([expect.objectContaining({ id: -1, row_count: 2 })]);
  });

  it('sends the list it was shown in, and says so and refreshes when that list is old', async () => {
    const user = userEvent.setup();
    vi.mocked(apiPost).mockRejectedValue(new Error('The list changed since it was shown.'));
    const onChanged = vi.fn();
    wrap(<CporVersionBar importJobId={42} summary={summary({ revision: 'r1' })} busy={false} onChanged={onChanged} />);
    await user.click(screen.getByTestId('cpor-version-review-medium'));
    await user.click(screen.getByText('Confirm 5 rows'));
    await waitFor(() => expect(apiPost).toHaveBeenCalledWith(
      `${JOB}/choose`, expect.objectContaining({ revision: 'r1' })
    ));
    expect(await screen.findByText('The list changed since it was shown.')).toBeInTheDocument();
    expect(onChanged).toHaveBeenCalledWith();
  });

  it('undoes one automatic batch', async () => {
    const user = userEvent.setup();
    vi.mocked(apiPost).mockResolvedValue({ undone: 4 });
    wrap(<CporVersionBar importJobId={42} busy={false} onChanged={vi.fn()} summary={summary({
      automatic_versions: [{ batch: 'abcdefgh', at: '2026-12-27T10:00:00+00:00', actor: null, rows: 4 }],
    })} />);
    expect(screen.getByText(/4 rows matched automatically on/)).toBeInTheDocument();
    await user.click(screen.getByTestId('cpor-version-undo-abcdefgh'));
    await waitFor(() => expect(apiPost).toHaveBeenCalledWith(`${JOB}/undo`, { batch: 'abcdefgh', confirm: true }));
    expect(await screen.findByText('4 rows set back to open.')).toBeInTheDocument();
  });

  it('offers the remaining rows of every shared name, one line each, not ticked', async () => {
    const user = userEvent.setup();
    vi.mocked(apiPost).mockResolvedValue({ updated: 8 });
    const onChanged = vi.fn();
    const products = [
      { product_id: 11, label: 'Version one', rows: 4, saved_rows: 1 }, { product_id: 22, label: 'Version two', rows: 0, saved_rows: 0 },
    ];
    const low = (over: object) => ({ ...group({ level: 'low', reason: 'No history' }), products, ...over });
    wrap(<CporVersionBar importJobId={42} busy={false} onChanged={onChanged} summary={summary({ remaining_versions: [
      low({ id: -3, line_ids: [8, 9], row_count: 2 }),
      low({ id: -4, token: 'MODEL-B', product_id: null, line_ids: [10], row_count: 1 }),
    ] })} />);
    expect(screen.getByTestId('cpor-version-review-medium')).toHaveTextContent('Review medium (2 groups) and remaining rows (2 names)');
    await user.click(screen.getByTestId('cpor-version-review-medium'));
    const rest = within(screen.getByTestId('cpor-version-remaining'));
    const boxes = rest.getAllByRole('checkbox');
    expect(boxes).toHaveLength(2);
    boxes.forEach((b) => expect(b).not.toBeChecked());
    expect(boxes[1]).toBeDisabled(); // no version to start from: pick one first
    expect(rest.getAllByText('No clear history')).toHaveLength(2);
    await user.click(rest.getByTestId('cpor-version-remaining-pick--4'));
    await user.click(await screen.findByRole('option', { name: 'Version two' }));
    await user.click(rest.getByTestId('cpor-version-remaining-all'));
    boxes.forEach((b) => expect(b).toBeChecked());
    await user.click(screen.getByText('Confirm 8 rows'));
    await waitFor(() => expect(apiPost).toHaveBeenCalledWith(`${JOB}/choose`, {
      choices: [
        { token: 'MODEL-A', product_id: 11, line_ids: [1, 2] },
        { token: 'MODEL-A', product_id: 22, line_ids: [3, 4, 5] },
        { token: 'MODEL-A', product_id: 11, line_ids: [8, 9], other_rows: 0 },
        { token: 'MODEL-B', product_id: 22, line_ids: [10], other_rows: 0 },
      ],
      confirm: true,
    }));
    expect(onChanged.mock.calls[0]![0]).toHaveLength(4);
  });
});
