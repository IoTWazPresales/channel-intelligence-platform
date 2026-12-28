import { describe, expect, it, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactElement } from 'react';

import { apiGet, apiPost } from '@/lib/api';
import { CporVersionBar, CporVersionChoices } from './CporProductVersions';
import type { CporHistoricalSummary, CporVersionGroup, CporVersionRow } from './cporHistoricalSteward.config';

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

  it('shows low rows first, unset, with the reason, and saves only what was picked', async () => {
    const user = userEvent.setup();
    const row = (over: Partial<CporVersionRow>): CporVersionRow => ({
      key: 1, customer: 'Shop', customer_matched: true, distributor: 'Dist', distributor_matched: true,
      start: '2025-10-06', end: '2025-11-02', level: 'medium', product_id: 11, reason: 'Medium reason',
      row_count: 1, line_ids: [1], case_codes: ['C1'], ...over,
    });
    vi.mocked(apiGet).mockResolvedValue({ token: 'MODEL A/1', rows: [
      row({}),
      row({ key: 2, level: 'low', product_id: null, line_ids: [5, 6], row_count: 2, customer: 'New shop',
        customer_matched: false, reason: 'The customer is not matched yet.' }),
    ] });
    vi.mocked(apiPost).mockResolvedValue({ updated: 2 });
    const onSave = vi.fn((_whole: boolean, save: () => Promise<unknown>) => { void save(); });
    wrap(<CporVersionChoices importJobId={42} token="MODEL A/1" busy={false} onSave={onSave} versions={[
      { dim_id: 11, label: 'Version one', score: 1, reason: '' }, { dim_id: 22, label: 'Version two', score: 1, reason: '' },
    ]} />);
    const reasons = await screen.findAllByText(/reason|not matched yet/);
    expect(reasons.map((r) => r.textContent)).toEqual(['The customer is not matched yet.', 'Medium reason']);
    expect(apiGet).toHaveBeenCalledWith(`${JOB}?token=MODEL%20A%2F1`, expect.anything());
    expect(screen.getByText('New shop (not matched)')).toBeInTheDocument();
    expect(screen.getByTestId('cpor-version-save')).toBeDisabled();
    await user.click(screen.getByTestId('cpor-version-pick-2'));
    await user.click(await screen.findByRole('option', { name: 'Version two' }));
    await user.click(screen.getByText('Save 2 rows'));
    await waitFor(() => expect(apiPost).toHaveBeenCalledWith(`${JOB}/choose`, {
      choices: [{ token: 'MODEL A/1', product_id: 22, line_ids: [5, 6] }], confirm: true,
    }));
    expect(onSave.mock.calls[0]![0]).toBe(false); // the medium row stays open
  });
});
