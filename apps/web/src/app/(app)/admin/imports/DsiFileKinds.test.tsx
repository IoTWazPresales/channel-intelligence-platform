import React from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { renderWithProviders } from '@/test-utils/renderWithProviders';

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), put: vi.fn() }));
vi.mock('@/lib/api', async (original) => ({
  ...(await original<typeof import('@/lib/api')>()),
  apiGet: api.get,
  apiPost: api.post,
  apiPut: api.put,
}));

import { DsiFileKinds, type FileKinds } from './DsiFileKinds';

const distributor: FileKinds['distributors'][number] = {
  distributor_id: 3,
  distributor_name: 'North Supply',
  kind: 'combined',
  suggested: 'combined',
  chosen_by: null,
  rows: 10,
  units: 40,
  return_units: 2,
  products: 4,
  first_date: '2026-01-01',
  last_date: '2026-01-31',
  open_customer_rows: 0,
  open_customer_units: 0,
  files_of_two_kinds: false,
  gave_way_to: [],
  took_over_from: [],
};
const answer = (loaded: boolean, change: Partial<typeof distributor> = {}): FileKinds => ({
  job_id: 7,
  loaded,
  kinds: [
    { value: 'own', label: 'Own file' },
    { value: 'combined', label: 'Combined file' },
    { value: 'own_without_customer_names', label: 'Own file without customer names' },
  ],
  distributors: [{ ...distributor, ...change }],
});
const effect = {
  distributor_id: 3,
  distributor_name: 'North Supply',
  rows_stop: 0,
  units_stop: 0,
  return_units_stop: 0,
  rows_back: 0,
  units_back: 0,
  return_units_back: 0,
  own_rows_not_counted: 0,
  own_units_not_counted: 0,
  own_return_units_not_counted: 0,
  files: [],
};

const show = () =>
  renderWithProviders(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <DsiFileKinds importJobId={7} />
    </QueryClientProvider>
  );

describe('DsiFileKinds (BACKLOG-349)', () => {
  beforeEach(() => {
    api.get.mockReset();
    api.post.mockReset().mockResolvedValue({ distributors: [effect] });
    api.put.mockReset();
  });

  it('shows what stopped counting and for which file', async () => {
    api.get.mockResolvedValue(
      answer(true, { gave_way_to: [{ job_id: 9, file_name: 'own.xlsx', reason: 'own_file', rows: 5, units: 30, return_units: 1 }] })
    );
    show();
    const row = (await screen.findByText('North Supply')).closest('tr') as HTMLElement;
    expect(row).toHaveTextContent('5 rows (30 units sold, 1 returned) of this file stopped counting; own.xlsx counts instead.');
    expect(api.post).not.toHaveBeenCalled();
  });

  it('says before applying how many rows and units stay open', async () => {
    api.get.mockResolvedValue(answer(false, { open_customer_rows: 3, open_customer_units: 12 }));
    show();
    const open = await screen.findByTestId('dsi-open-customers');
    expect(open).toHaveTextContent('3 rows with 12 units wait for a customer and will not be loaded yet.');
    expect(within(open).queryByRole('button')).toBeNull();
  });

  it('previews a changed kind and saves only after that', async () => {
    api.get.mockResolvedValue(answer(true));
    api.post.mockResolvedValue({
      distributors: [
        { ...effect, files: [{ from_job_id: 9, from_file: 'all.xlsx', to_job_id: 7, to_file: 'this.xlsx', rows: 2, units: 8, return_units: 0 }] },
      ],
    });
    api.put.mockResolvedValue(answer(true, { kind: 'own' }));
    show();
    await screen.findByText('North Supply');
    fireEvent.mouseDown(screen.getByRole('combobox'));
    fireEvent.click(await screen.findByRole('option', { name: 'Own file' }));
    expect(await screen.findByTestId('dsi-file-kinds-effect')).toHaveTextContent(
      '2 rows (8 units sold) of all.xlsx stop counting; this.xlsx counts instead.'
    );
    expect(api.put).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() =>
      expect(api.put).toHaveBeenCalledWith('/api/v1/imports/jobs/7/file-kinds', { kinds: [{ distributor_id: 3, kind: 'own' }] })
    );
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Save' })).toBeNull());
  });

  it('keeps a kind chosen before applying at once, so that Apply uses it', async () => {
    api.get.mockResolvedValue(answer(false));
    api.put.mockResolvedValue(answer(false, { kind: 'own' }));
    show();
    await screen.findByText('North Supply');
    fireEvent.mouseDown(screen.getByRole('combobox'));
    fireEvent.click(await screen.findByRole('option', { name: 'Own file' }));
    await waitFor(() =>
      expect(api.put).toHaveBeenCalledWith('/api/v1/imports/jobs/7/file-kinds', { kinds: [{ distributor_id: 3, kind: 'own' }] })
    );
    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull();
  });

  it('warns when one upload holds two kinds of file for a distributor', async () => {
    api.get.mockResolvedValue(answer(false, { files_of_two_kinds: true }));
    show();
    expect(await screen.findByTestId('dsi-files-of-two-kinds')).toHaveTextContent('North Supply');
  });

  it('adds the matched rows of a loaded file on request', async () => {
    api.get.mockResolvedValue(answer(true, { open_customer_rows: 1, open_customer_units: 1 }));
    show();
    fireEvent.click(await screen.findByRole('button', { name: 'Add matched rows' }));
    await waitFor(() => expect(api.post).toHaveBeenCalledWith('/api/v1/imports/jobs/7/add-matched-rows'));
  });
});
