import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

import { apiGet, apiPost } from '@/lib/api';
import { stewardWriteAccess, useStewardWriteAccess } from '@/features/shell/stewardAccess';
import { CporHistoricalImportJobResolutionSection } from './CporHistoricalImportJobResolutionSection';
import type { CporHistoricalSummary, CporVersionLevel, CporVersionRow } from './cporHistoricalSteward.config';

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  apiGet: vi.fn(),
  apiPost: vi.fn(),
}));
vi.mock('@/features/shell/stewardAccess', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/features/shell/stewardAccess')>()),
  useStewardWriteAccess: vi.fn(),
}));

const JOB = '/api/v1/cpor/historical-import/jobs/42';
const SHARED = 'MODEL A/1';
type Row = { id: number; customer: string; level: CporVersionLevel; suggested: number | null; saved: number | null };
type Undo = { keys: string[]; forget?: string[]; expected_rows?: Record<string, number> };

/** Two products share MODEL A/1; MODEL B has one. Answers like the real endpoints. */
class Server {
  rows: Row[] = [
    ...Array.from({ length: 4 }, (_, i) => ({ id: 1 + i, customer: 'Shop High', level: 'high' as const, suggested: 11, saved: null })),
    { id: 5, customer: 'Shop Medium', level: 'medium', suggested: 22, saved: null },
    { id: 6, customer: 'Shop Low', level: 'low', suggested: null, saved: null },
    { id: 7, customer: 'New Shop', level: 'low', suggested: null, saved: null },
  ];
  plainOpen = true;
  reads = 0;
  refuse: string | null = null;
  remembered = true;
  posts: Array<{ path: string; body: Record<string, unknown> }> = [];
  matched = [
    { key: '301:name:9:11', id: 301, entity: 'product', token: SHARED, target_id: 11, target: '90NB-1 · Laptop', row_count: 3,
      how: 'whole_name', level: null, by: 'Steward One', at: '2026-12-28T17:51:49+00:00' },
    { key: '401:name:8:5', id: 401, entity: 'customer', token: 'Old Shop', target_id: 5, target: 'Real Shop', row_count: 6,
      how: 'whole_name', level: null, by: 'Steward Two', at: '2026-12-22T10:00:00+00:00' },
  ];

  open = () => this.rows.filter((r) => r.saved == null);
  brief = () => (['high', 'medium', 'low'] as const).flatMap((level, i) => {
    const rows = this.open().filter((r) => r.level === level);
    return rows.length ? [{ id: -1 - i, level, product_id: rows[0]!.suggested, label: rows[0]!.suggested ? 'Laptop' : null, row_count: rows.length }] : [];
  });

  summary(): CporHistoricalSummary {
    this.reads += 1;
    const base = { entity: 'product', status: 'unresolved' };
    const product = [
      ...(this.open().length ? [{
        ...base, id: 301, token: SHARED, row_count: this.open().length, plan_class: 'needs_review', version_groups: this.brief(),
        suggestions: [{ dim_id: 11, label: 'Laptop', score: 1, reason: 'exact' }, { dim_id: 22, label: 'Laptop', score: 1, reason: 'exact' }],
      }] : []),
      ...(this.plainOpen ? [{
        ...base, id: 302, token: 'MODEL B', row_count: 2, plan_class: 'needs_review',
        suggestions: [{ dim_id: 33, label: 'Phone', score: 1, reason: 'exact' }],
      }] : []),
    ];
    return {
      id: 42, stage: 'validated', status: 'completed', file_name: 'x.xlsx', staging_count: 20, cases_ready: 1, cases_blocked: 1,
      revision: String(this.reads), unresolved_counts: { product: product.length, customer: 0, distributor: 0 },
      candidate_snapshot: { product, customer: [], distributor: [] }, plan: { summary: {}, rows: [] },
    };
  }

  versions() {
    const of = (id: number, level?: string) => this.open().filter((r) => r.suggested === id && (!level || r.level === level));
    const product = (id: number, part: string, status: string) => ({
      product_id: id, part_number: part, ean: id === 11 ? '4711' : null, name: 'Laptop', differs: [{ field: 'Status', value: status }],
      rows: of(id).length, customers: new Set(of(id).map((r) => r.customer)).size, high: of(id, 'high').length, medium: of(id, 'medium').length,
      saved_rows: this.rows.filter((r) => r.saved === id).length,
    });
    const rows: CporVersionRow[] = this.open().map((r) => ({
      key: r.id, customer: r.customer, customer_matched: true, distributor: 'Dist', distributor_matched: true, start: '2025-10-06',
      end: '2025-11-02', level: r.level, product_id: r.suggested, reason: `Reason ${r.id}`, row_count: 1, line_ids: [r.id], case_codes: ['C'],
    }));
    return { token: SHARED, products: [product(11, '90NB-1', 'Published'), product(22, '90NB-2', 'Disabled')], most_suggested: 11, rows };
  }

  get = async (path: string) => {
    if (path.startsWith(`${JOB}/summary`)) return this.summary();
    if (path.startsWith(`${JOB}/product-versions`)) return this.versions();
    if (path === `${JOB}/matched-names`) return { names: [...this.matched] };
    if (path.startsWith('/api/v1/products')) return { items: [{ id: 99, sku: 'ZZ-9', name: 'Other thing' }] };
    return { items: [] };
  };

  post = async (path: string, body: Record<string, unknown>) => {
    this.posts.push({ path, body });
    if (path.endsWith('/choose')) {
      if (this.refuse) throw new Error(this.refuse);
      let updated = 0;
      for (const c of body.choices as Array<{ product_id: number; line_ids: number[] }>) {
        for (const r of this.rows.filter((x) => c.line_ids.includes(x.id))) {
          if (r.saved != null) throw new Error('Some of these rows changed.');
          r.saved = c.product_id;
          updated += 1;
        }
      }
      return { updated };
    }
    if (path.includes('/steward-bulk-')) {
      const target = body.product_id as number;
      const results = (body.candidate_ids as number[]).map((id) => (id === 301
        ? { candidate_id: 301, entity_type: 'product', token: SHARED, ok: true, row_count: this.open().length, outcome: 'mapped',
          shared_name: { products: 2, rows: this.open().length, of_this_name: target < 30,
            other_rows: this.open().filter((r) => r.suggested && r.suggested !== target).length } }
        : { candidate_id: id, entity_type: 'product', token: 'MODEL B', ok: true, row_count: 2, outcome: 'mapped', shared_name: null }));
      if (path.endsWith('apply')) {
        for (const r of results) if (r.candidate_id === 301) this.open().forEach((x) => { x.saved = target; }); else this.plainOpen = false;
      }
      return { import_job_id: 42, action: body.action, applied: results.length, failed: 0, results, totals: { ok_count: results.length } };
    }
    if (path.includes('/matched-names/undo')) {
      const { keys, forget = [] } = body as Undo;
      const results = keys.map((key) => {
        const n = this.matched.find((m) => m.key === key)!;
        const stay = n.entity === 'customer' ? 2 : 0;
        return { key, ok: true, entity: n.entity, token: n.token, target: n.target, row_count: n.row_count - stay, stay_loaded: stay,
          stay_other: 0, remembered: n.entity === 'customer' && this.remembered, detail: null, forgotten: forget.includes(key) };
      });
      const sum = (k: 'row_count' | 'stay_loaded') => results.reduce((n, r) => n + r[k], 0);
      if (path.endsWith('/undo')) {
        this.matched = this.matched.flatMap((m) => {
          const r = results.find((x) => x.key === m.key);
          return !r ? [m] : r.stay_loaded ? [{ ...m, row_count: r.stay_loaded }] : [];
        });
      }
      return { results, totals: { ok_count: results.length, not_ok_count: 0, rows: sum('row_count'), stay_loaded: sum('stay_loaded'), stay_other: 0, remembered: 1 } };
    }
    throw new Error(`unexpected ${path}`);
  };

  of = (end: string) => this.posts.filter((p) => p.path.endsWith(end)).map((p) => p.body);
}

async function show(server: Server, role: 'steward' | 'planner' = 'steward') {
  vi.mocked(useStewardWriteAccess).mockReturnValue(stewardWriteAccess(role));
  vi.mocked(apiGet).mockImplementation(server.get as never);
  vi.mocked(apiPost).mockImplementation(server.post as never);
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  render(<QueryClientProvider client={qc}><CporHistoricalImportJobResolutionSection importJobId={42} /></QueryClientProvider>);
  await screen.findByText(SHARED);
  return userEvent.setup({ delay: null });
}
type User = ReturnType<typeof userEvent.setup>;
const openName = async (user: User) => {
  await user.click(screen.getByTestId('cpor-historical-row-map-301'));
  return within(await screen.findByTestId('cpor-shared-name'));
};
const drawerGone = () => waitFor(() => expect(screen.queryByTestId('cpor-shared-name')).not.toBeInTheDocument());

describe('CPOR names several products share', () => {
  beforeEach(() => vi.clearAllMocks());

  it('opens with one line per product and no button that maps the whole name at once', async () => {
    const user = await show(new Server());
    const drawer = await openName(user);
    const first = drawer.getByTestId('cpor-shared-product-11');
    expect(first).toHaveTextContent('90NB-1 · EAN 4711');
    expect(first).toHaveTextContent('Suggested for 4 rows of 1 customer: 4 High, 0 Medium');
    expect(first).toHaveTextContent('Status: Published');
    expect(drawer.getByTestId('cpor-shared-product-22')).toHaveTextContent('EAN not set');
    expect(drawer.getByText(/7 rows open, 2 without a suggestion/)).toBeInTheDocument();
    expect(screen.queryByText('Map to this master')).not.toBeInTheDocument();
    expect(drawer.queryByTestId('cpor-shared-rows')).not.toBeInTheDocument();
  });

  it('is done in two clicks: all suggestions, then the rest', async () => {
    const server = new Server();
    const user = await show(server);
    const drawer = await openName(user);
    await user.click(drawer.getByText('Accept all suggestions (5 rows)')); // click 1
    expect(server.of('/choose')[0]).toEqual({ confirm: true, choices: [
      { token: SHARED, product_id: 22, line_ids: [5], other_rows: 0 },
      { token: SHARED, product_id: 11, line_ids: [1, 2, 3, 4], other_rows: 0 },
    ] });
    // At once, before the list is read again: the drawer stays for the rows that are left.
    await waitFor(() => expect(drawer.queryByTestId('cpor-shared-accept-all')).not.toBeInTheDocument());
    const rest = drawer.getByText('Use one version for the remaining 2 rows');
    expect(drawer.getByTestId('cpor-shared-rest-pick')).toHaveTextContent('90NB-1');
    await waitFor(() => expect(rest).toBeEnabled());
    expect(server.reads).toBe(1);
    await user.click(rest); // click 2
    expect(server.of('/choose')[1]).toEqual({ confirm: true, choices: [
      { token: SHARED, product_id: 11, line_ids: [6, 7], other_rows: 0 },
    ] });
    await drawerGone();
    await waitFor(() => expect(screen.queryByText(SHARED)).not.toBeInTheDocument());
    await waitFor(() => expect(server.reads).toBe(2)); // one refresh for both
    expect(server.rows.map((r) => r.saved)).toEqual([11, 11, 11, 11, 22, 11, 11]);
  });

  it('keeps the drawer and says why when a save is refused', async () => {
    const server = new Server();
    server.refuse = 'The suggestions changed since they were shown.';
    const user = await show(server);
    const drawer = await openName(user);
    await user.click(drawer.getByTestId('cpor-shared-accept-all'));
    expect(await drawer.findByText(server.refuse)).toBeInTheDocument();
    expect(drawer.getByTestId('cpor-shared-accept-all')).toHaveTextContent('5 rows');
  });

  it('filters the rows, and gives the ticked ones one version', async () => {
    const server = new Server();
    const user = await show(server);
    const drawer = await openName(user);
    await user.click(drawer.getByTestId('cpor-shared-toggle-rows'));
    const list = within(drawer.getByTestId('cpor-shared-rows'));
    expect(list.getByText('7 rows shown, 0 ticked')).toBeInTheDocument();
    await user.click(list.getByTestId('cpor-shared-level'));
    await user.click(await screen.findByRole('option', { name: 'High' }));
    expect(list.getByText('4 rows shown, 0 ticked')).toBeInTheDocument();
    await user.click(list.getByTestId('cpor-shared-level'));
    await user.click(await screen.findByRole('option', { name: 'All levels' }));
    await user.type(list.getByLabelText('Filter by customer'), 'shop me');
    await user.click(list.getByLabelText('Tick all rows shown'));
    await user.clear(list.getByLabelText('Filter by customer'));
    await user.click(list.getByLabelText(/Tick New Shop/));
    await user.click(list.getByTestId('cpor-shared-ticked-pick'));
    await user.click(await screen.findByRole('option', { name: '90NB-1 · Laptop' }));
    expect(list.getByText(/1 ticked row has a suggestion for another version/)).toBeInTheDocument();
    await user.click(list.getByText('Use this version for 2 ticked rows'));
    expect(server.of('/choose')).toEqual([{ confirm: true, choices: [
      { token: SHARED, product_id: 11, line_ids: [7, 5], other_rows: 1 },
    ] }]);
    await waitFor(() => expect(list.getByText('5 rows shown, 0 ticked')).toBeInTheDocument());
  });

  it('warns before one version for all, also for the search, and saves only after that', async () => {
    const server = new Server();
    const user = await show(server);
    const drawer = await openName(user);
    await user.type(screen.getByLabelText('Map product to…'), 'other');
    await user.click(await screen.findByRole('option', { name: /ZZ-9/ }));
    await user.click(screen.getByText('Use this product for all open rows…'));
    let dialog = within(await screen.findByRole('dialog'));
    expect(dialog.getByTestId('cpor-bulk-shared')).toHaveTextContent('this is not one of them. 7 row(s) get this version. 5 of them');
    await user.click(dialog.getByRole('button', { name: 'Close' }));
    expect(server.of('-apply')).toEqual([]);
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    await user.click(drawer.getByTestId('cpor-shared-for-all'));
    await user.click(drawer.getByTestId('cpor-shared-for-all-check'));
    dialog = within(await screen.findByRole('dialog'));
    expect(dialog.getByTestId('cpor-bulk-shared')).toHaveTextContent('7 row(s) get this version. 1 of them has a suggestion for another one.');
    await user.click(dialog.getByRole('button', { name: 'Map 1' }));
    await waitFor(() => expect(server.of('-apply')).toEqual([expect.objectContaining({
      action: 'resolve_product', product_id: 11, candidate_ids: [301], expected_rows: { 301: 7 }, expected_other_rows: { 301: 1 },
    })]));
    await drawerGone();
  });

  it('lists the warning per name in Bulk map, only for the shared one', async () => {
    const server = new Server();
    const user = await show(server);
    for (const n of [SHARED, 'MODEL B']) await user.click(within(screen.getByText(n).closest('tr')!).getByRole('checkbox'));
    await user.click(screen.getByTestId('cpor-bulk-map-open'));
    await user.type(screen.getByLabelText('Map the ticked names to…'), 'other');
    await user.click(await screen.findByRole('option', { name: /ZZ-9/ }));
    await user.click(screen.getByTestId('cpor-bulk-preview'));
    const dialog = within(await screen.findByRole('dialog'));
    expect(dialog.getAllByTestId('cpor-bulk-shared')).toHaveLength(1);
    expect(dialog.getByTestId('cpor-bulk-shared-warning')).toHaveTextContent('5 row(s) have a suggestion for another version.');
    await user.click(dialog.getByRole('button', { name: 'Map 2' }));
    await waitFor(() => expect(server.of('-apply')[0]).toMatchObject({ expected_other_rows: { 301: 5 } }));
  });

  it('leaves a name with one product as it was', async () => {
    const user = await show(new Server());
    await user.click(screen.getByTestId('cpor-historical-row-map-302'));
    expect(await screen.findByText('Map to this master')).toBeInTheDocument();
    expect(screen.getByText('Map token (override)')).toBeInTheDocument();
    expect(screen.queryByTestId('cpor-shared-name')).not.toBeInTheDocument();
  });
});

describe('CPOR matched names', () => {
  beforeEach(() => vi.clearAllMocks());
  const list = async (user: User) => {
    await user.click(screen.getByTestId('cpor-matched-toggle'));
    await screen.findByText('Old Shop');
    return within(screen.getByTestId('cpor-matched-names'));
  };

  it('sets several back to open, says what stays, and forgets a remembered name', async () => {
    const server = new Server();
    const user = await show(server);
    const names = await list(user);
    expect(names.getByText('Real Shop').closest('tr')).toHaveTextContent('Steward Two');
    await user.click(names.getByLabelText('Select all matched names shown'));
    await user.click(names.getByTestId('cpor-matched-undo-selected'));
    const dialog = within(await screen.findByTestId('cpor-matched-dialog'));
    expect(dialog.getByText('2 rows stay: their cases are already loaded in CIP.')).toBeInTheDocument();
    await user.click(dialog.getByLabelText(/Forget Old Shop too/));
    await user.click(dialog.getByText('Set 7 rows back to open'));
    await waitFor(() => expect(server.of('/undo')).toEqual([{
      keys: ['301:name:9:11', '401:name:8:5'], forget: ['401:name:8:5'], expected_rows: { '301:name:9:11': 3, '401:name:8:5': 4 },
    }]));
    expect(await names.findByTestId('cpor-matched-message')).toHaveTextContent(
      '2 matches set back to open: 7 rows. 2 rows stayed, because their cases are already loaded in CIP. 1 name forgotten'
    );
    await waitFor(() => expect(names.queryByText('90NB-1 · Laptop')).not.toBeInTheDocument());
    expect(names.getByText('Real Shop').closest('tr')).toHaveTextContent('2');
    await waitFor(() => expect(server.reads).toBe(2)); // one refresh of the open list
  });

  it('finds one by filter, and does not offer a planner to forget it', async () => {
    const server = new Server();
    const user = await show(server, 'planner');
    const names = await list(user);
    await user.type(names.getByLabelText('Find a name, record or person'), 'two');
    expect(names.queryByText('90NB-1 · Laptop')).not.toBeInTheDocument();
    await user.click(names.getByTestId('cpor-matched-undo-401:name:8:5'));
    const dialog = within(await screen.findByTestId('cpor-matched-dialog'));
    expect(dialog.getByText(/A steward or an admin can have it forgotten/)).toBeInTheDocument();
    expect(dialog.queryByRole('checkbox')).not.toBeInTheDocument();
    await user.click(dialog.getByText('Cancel'));
    expect(server.of('/undo')).toEqual([]);
  });
});
