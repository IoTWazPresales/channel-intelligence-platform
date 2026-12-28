import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

import { apiGet, apiPost } from '@/lib/api';
import { stewardWriteAccess, useStewardWriteAccess } from '@/features/shell/stewardAccess';
import { cporNamesCsv } from './CporNamesExport';
import { CporFileAccount } from './CporFileAccount';
import { CporHistoricalImportJobResolutionSection } from './CporHistoricalImportJobResolutionSection';
import type { CporEntityTabId, CporFileAccountData, CporHistoricalSummary } from './cporHistoricalSteward.config';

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
type Body = {
  action: string; candidate_ids: number[]; map_existing?: Record<string, number>; notes?: string | null;
  display_names?: Record<string, string>; remember_name?: boolean; distributor_id?: number;
};
type Name = { id: number; entity: CporEntityTabId; token: string; state: 'open' | 'done' | 'ignored' };

/** Keeps which names are open or ignored, and answers like the real endpoints. */
class Server {
  names: Name[];
  /** Names a record already has, with that record. */
  existing: Record<string, { id: number; name: string; code: string }> = {};
  invalid = new Set<string>();
  bodies: Array<{ step: string; body: Body }> = [];

  constructor(names: Array<[CporEntityTabId, string]>) {
    this.names = names.map(([entity, token], i) => ({ id: 301 + i, entity, token, state: 'open' as const }));
  }

  of = (entity: CporEntityTabId) => this.names.filter((n) => n.entity === entity && n.state === 'open');

  summary(): CporHistoricalSummary {
    const rows = (entity: CporEntityTabId) => this.of(entity).map((n) => ({
      id: n.id, entity, token: n.token, status: 'unresolved', row_count: 2, plan_class: 'no_match', suggestions: [],
    }));
    return {
      id: 42, stage: 'validated', status: 'completed', file_name: 'x.xlsx', staging_count: 20,
      cases_ready: 1, cases_blocked: 1, revision: String(this.bodies.length),
      unresolved_counts: Object.fromEntries((['product', 'customer', 'distributor'] as const).map((e) => [e, this.of(e).length])),
      candidate_snapshot: { product: rows('product'), customer: rows('customer'), distributor: rows('distributor') },
      plan: { summary: {}, rows: [] },
      ignored: {
        names: this.names.filter((n) => n.state === 'ignored').map((n) => ({
          id: n.id, entity: n.entity, token: n.token, row_count: 2, case_count: 1, total_units: 5,
          total_support: 100, by: 'Steward One', at: '2026-12-28T10:00:00+00:00', notes: 'Not ours',
        })),
        cases_left_out: [], cases_partly: {},
      },
    };
  }

  get = async (path: string) => {
    if (path.startsWith(`${JOB}/summary`)) return this.summary();
    if (path.startsWith('/api/v1/catalog/')) return [{ id: 1, code: 'X', name: 'First' }];
    if (path.startsWith('/api/v1/distributors')) {
      return { items: [{ id: 77, distributor_code: 'D77', distributor_name: 'Known Distribution' }] };
    }
    return { items: [] };
  };

  post = async (path: string, body: Body) => {
    const step = path.split('steward-bulk-')[1];
    if (!step) throw new Error(`unexpected ${path}`);
    this.bodies.push({ step, body });
    const creating = body.action.startsWith('create_');
    const results = body.candidate_ids.map((id) => {
      const n = this.names.find((x) => x.id === id)!;
      const base = { candidate_id: id, entity_type: n.entity, token: n.token, row_count: 2 };
      const known = this.existing[n.token];
      if (creating && known && body.map_existing?.[id] !== known.id) {
        return { ...base, ok: false, skip_reason: 'already_exists', detail: `${known.name} already exists.`, existing: known };
      }
      if (creating && this.invalid.has(n.token)) {
        return { ...base, ok: false, skip_reason: 'invalid_name', detail: 'This is not a valid name.' };
      }
      const outcome = { ignore: 'ignored', restore: 'restored' }[body.action] ?? (creating && !known ? 'created' : 'mapped');
      if (step === 'apply') n.state = outcome === 'ignored' ? 'ignored' : outcome === 'restored' ? 'open' : 'done';
      return { ...base, ok: true, outcome, proposed_display_name: n.token };
    });
    const ok = results.filter((r) => r.ok).length;
    return {
      import_job_id: 42, action: body.action, applied: ok, failed: results.length - ok, results,
      totals: {
        ok_count: ok,
        ...(['ignore', 'restore'].includes(body.action) ? { effect: {
          rows: 4, cases: 2, planned_units: 30, sold_units: 12, support: 2000, support_usd: 110, currency_code: 'ZAR',
          cases_whole: ['CASE-1'], cases_partly: ['CASE-2'], cases_in_cip: [],
        } } : {}),
      },
    };
  };

  get applied() {
    return this.bodies.filter((b) => b.step === 'apply').map((b) => b.body);
  }
}

async function show(server: Server, tab: CporEntityTabId, role: 'steward' | 'planner' = 'steward') {
  vi.mocked(useStewardWriteAccess).mockReturnValue(stewardWriteAccess(role));
  vi.mocked(apiGet).mockImplementation(server.get as never);
  vi.mocked(apiPost).mockImplementation(server.post as never);
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  render(<QueryClientProvider client={qc}><CporHistoricalImportJobResolutionSection importJobId={42} /></QueryClientProvider>);
  const user = userEvent.setup({ delay: null });
  await user.click(await screen.findByTestId(`cpor-historical-tab-${tab}`));
  await screen.findByText(server.of(tab)[0]!.token);
  return user;
}

type User = ReturnType<typeof userEvent.setup>;
const row = (name: string) => screen.queryAllByText(name).map((e) => e.closest('tr')).find(Boolean) ?? null;
const tick = async (user: User, ...names: string[]) => {
  for (const n of names) await user.click(within(row(n)!).getByRole('checkbox'));
};
const preview = async (user: User) => {
  await user.click(screen.getByTestId('cpor-bulk-preview'));
  return within(await screen.findByRole('dialog'));
};
/** What the action menu of the open form offers. */
const menu = async (user: User) => {
  fireEvent.mouseDown(within(screen.getByTestId('cpor-bulk-form')).getByRole('combobox', { name: 'Action' }));
  const options = within(await screen.findByRole('listbox')).getAllByRole('option').map((o) => o.getAttribute('data-value')).filter(Boolean);
  await user.keyboard('{Escape}');
  return options;
};

const EXPECTED = {
  product: ['resolve_product', 'ignore'],
  customer: ['map_customer', 'create_provisional_customer', 'ignore'],
  distributor: ['map_distributor', 'create_provisional_distributor', 'ignore'],
};

describe('CPOR matching actions', () => {
  beforeEach(() => vi.clearAllMocks());

  it.each(['product', 'customer', 'distributor'] as const)(
    'offers every %s action from the list, for ticked names and in the drawer', async (entity) => {
      const user = await show(new Server([[entity, 'Name A'], [entity, 'Name B']]), entity);
      const creates = entity !== 'product';
      // From the list.
      expect(screen.getByTestId('cpor-historical-row-map-301')).toBeEnabled();
      expect(screen.getByTestId('cpor-historical-row-ignore-301')).toBeEnabled();
      expect(Boolean(screen.queryByTestId('cpor-historical-row-create-301'))).toBe(creates);
      // For ticked names. The open form takes no other action away.
      const toolbar = ['cpor-bulk-map-open', 'cpor-bulk-ignore-open', 'cpor-plan-select-visible-ready',
        'cpor-resolution-plan-apply-selected', 'cpor-names-export', ...(creates ? ['cpor-bulk-provisional-open'] : [])];
      toolbar.forEach((id) => expect(screen.getByTestId(id)).toBeInTheDocument());
      await tick(user, 'Name A', 'Name B');
      await user.click(screen.getByTestId('cpor-bulk-map-open'));
      expect(await menu(user)).toEqual(EXPECTED[entity]);
      toolbar.forEach((id) => expect(screen.getByTestId(id)).toBeInTheDocument());
      if (creates) expect(screen.getByText(/^Review suggestions/)).toBeInTheDocument();
      await user.click(screen.getByTestId('cpor-bulk-cancel'));
      // In the drawer.
      await user.click(screen.getByTestId('cpor-historical-row-ignore-301'));
      const drawer = within(await screen.findByTestId('cpor-historical-candidate-steward-drawer'));
      expect(drawer.getByTestId('cpor-historical-drawer-map')).toBeInTheDocument();
      expect(await menu(user)).toEqual(EXPECTED[entity]);
    }, 20000
  );

  it('lets a planner match and ignore, and says who can create', async () => {
    const user = await show(new Server([['distributor', 'Name A']]), 'distributor', 'planner');
    expect(screen.queryByTestId('cpor-bulk-provisional-open')).not.toBeInTheDocument();
    expect(screen.queryByTestId('cpor-historical-row-create-301')).not.toBeInTheDocument();
    await tick(user, 'Name A');
    await user.click(screen.getByTestId('cpor-bulk-map-open'));
    expect(await menu(user)).toEqual(['map_distributor', 'ignore']);
    expect(screen.getByText('Creating a new distributor needs a steward or an admin.')).toBeInTheDocument();
  });

  it('creates several distributors, skips one that exists and one that is not valid, then maps the first', async () => {
    const server = new Server([['distributor', 'New One'], ['distributor', 'There'], ['distributor', 'Unknown'], ['distributor', 'New Two']]);
    server.existing.There = { id: 9, name: 'There Ltd', code: 'T9' };
    server.invalid.add('Unknown');
    const user = await show(server, 'distributor');
    await tick(user, 'New One', 'There', 'Unknown', 'New Two');
    await user.click(screen.getByTestId('cpor-bulk-provisional-open'));
    const name = screen.getByLabelText('Name for New Two');
    await user.clear(name);
    await user.type(name, 'New Two Wholesale');
    const dialog = await preview(user);
    const skipped = within(dialog.getByTestId('cpor-bulk-preview-skipped'));
    expect(skipped.getByText(/There Ltd already exists/)).toBeInTheDocument();
    expect(skipped.getByText(/not a valid name/)).toBeInTheDocument();
    expect(server.applied).toHaveLength(0);
    await user.click(dialog.getByRole('button', { name: 'Create 2' }));

    const result = await screen.findByTestId('cpor-bulk-result');
    expect(result).toHaveTextContent('Created and mapped 2. 2 skipped.');
    expect(server.applied[0]).toMatchObject({
      action: 'create_provisional_distributor', candidate_ids: [301, 302, 303, 304],
      display_names: { 304: 'New Two Wholesale' }, expected_rows: { 301: 2, 302: 2, 303: 2, 304: 2 },
    });
    expect(row('New One')).toBeNull();
    expect(row('There')).not.toBeNull();
    expect(row('Unknown')).not.toBeNull();
    await user.click(within(result).getByRole('button', { name: 'Map to the existing There Ltd' }));
    await waitFor(() => expect(row('There')).toBeNull());
    expect(server.applied[1]).toMatchObject({ candidate_ids: [302], map_existing: { 302: 9 } });
    expect(screen.getAllByTestId('cpor-bulk-result')[0]).toHaveTextContent('Mapped 1.');
  }, 20000);

  it('can map to the existing record straight from the preview', async () => {
    const server = new Server([['customer', 'There']]);
    server.existing.There = { id: 9, name: 'There Ltd', code: 'T9' };
    const user = await show(server, 'customer');
    await user.click(screen.getByTestId('cpor-historical-row-create-301'));
    const dialog = await preview(user);
    expect(dialog.getByRole('button', { name: 'Nothing to do' })).toBeDisabled();
    await user.click(dialog.getByLabelText('Map There to the existing There Ltd'));
    await user.click(dialog.getByRole('button', { name: 'Map 1 to existing' }));
    await waitFor(() => expect(server.applied[0]).toMatchObject({ map_existing: { 301: 9 } }));
  });

  it('maps ticked distributors to one existing record and remembers them only when asked', async () => {
    const server = new Server([['distributor', 'Name A'], ['distributor', 'Name B']]);
    const user = await show(server, 'distributor');
    await tick(user, 'Name A', 'Name B');
    await user.click(screen.getByTestId('cpor-bulk-map-open'));
    expect(screen.getByTestId('cpor-bulk-preview')).toBeDisabled();
    await user.click(screen.getByLabelText('Map the ticked names to…'));
    await user.click(await screen.findByRole('option', { name: /Known Distribution/ }));
    await user.click(screen.getByLabelText('Remember for future imports from this source'));
    await user.click((await preview(user)).getByRole('button', { name: 'Map 2' }));
    await waitFor(() => expect(server.applied[0]).toMatchObject({
      action: 'map_distributor', distributor_id: 77, candidate_ids: [301, 302], remember_name: true,
    }));
  });

  it('shows what an ignore leaves out before it is confirmed, then brings the name back', async () => {
    const server = new Server([['product', 'Name A'], ['product', 'Name B']]);
    const user = await show(server, 'product');
    await tick(user, 'Name A', 'Name B');
    await user.click(screen.getByTestId('cpor-bulk-ignore-open'));
    await user.type(screen.getByLabelText('Notes (optional)'), 'Not ours');
    const dialog = await preview(user);
    const effect = dialog.getByTestId('cpor-bulk-effect');
    expect(effect).toHaveTextContent('4 row(s) in 2 case(s) are left out of the import: 30 planned units, 12 sold units, 2,000 ZAR support (110 USD).');
    expect(effect).toHaveTextContent('Cases that do not load at all (1)CASE-1');
    expect(server.applied).toHaveLength(0);
    await user.click(dialog.getByRole('button', { name: 'Ignore 2' }));
    await waitFor(() => expect(row('Name A')).toBeNull());
    expect(server.applied[0]).toMatchObject({ action: 'ignore', notes: 'Not ours' });

    const panel = within(await screen.findByTestId('cpor-ignored-names'));
    await user.click(panel.getByTestId('cpor-ignored-toggle'));
    expect(panel.getAllByText('Steward One, 2026-12-28')).toHaveLength(2);
    await user.click(panel.getByLabelText('Select all ignored names'));
    await user.click(panel.getByTestId('cpor-ignored-restore-selected'));
    const back = within(await screen.findByRole('dialog'));
    expect(await back.findByText(/come back into the import/)).toBeInTheDocument();
    await user.click(back.getByRole('button', { name: 'Bring back 2' }));
    await waitFor(() => expect(row('Name A')).not.toBeNull());
    expect(server.applied[1]).toMatchObject({ action: 'restore', candidate_ids: [301, 302] });
    expect(screen.queryByTestId('cpor-ignored-names')).not.toBeInTheDocument();
  }, 20000);

  it('brings one ignored name back and leaves the other', async () => {
    const server = new Server([['product', 'Open'], ['customer', 'Out A'], ['distributor', 'Out B']]);
    server.names.slice(1).forEach((n) => { n.state = 'ignored'; });
    const user = await show(server, 'product');
    await user.click(screen.getByTestId('cpor-ignored-toggle'));
    await user.click(screen.getByTestId('cpor-ignored-restore-302'));
    await user.click(await screen.findByRole('button', { name: 'Bring back 1' }));
    await waitFor(() => expect(screen.queryByText('Out A')?.closest('tr') ?? null).toBeNull());
    expect(screen.getByText('Out B')).toBeInTheDocument();
  });

  it('says so in the form when no name is ticked', async () => {
    const user = await show(new Server([['product', 'Name A']]), 'product');
    await user.click(screen.getByTestId('cpor-bulk-ignore-open'));
    expect(screen.getByText('Tick the names in the list first.')).toBeInTheDocument();
    expect(screen.getByTestId('cpor-bulk-preview')).toBeDisabled();
  });

  it('puts the names back with the message when the whole save is refused', async () => {
    const server = new Server([['product', 'Name A']]);
    const user = await show(server, 'product');
    await user.click(screen.getByTestId('cpor-historical-row-ignore-301'));
    const dialog = await preview(user);
    vi.mocked(apiPost).mockRejectedValueOnce(new Error('Refresh the job and wait for validation to finish.'));
    await user.click(dialog.getByRole('button', { name: 'Ignore 1' }));
    expect(await screen.findByText(/Not saved: Name A\. Refresh the job/)).toBeInTheDocument();
    expect(row('Name A')).not.toBeNull();
  });

  it('accounts for every row of the file', () => {
    const group = (rows: number) => ({ rows, cases: rows, estimate_qty: rows * 10 });
    render(<CporFileAccount account={{
      load: group(5), held: group(2), ignored: group(1), file_leaves_out: group(0), no_case_id: group(0), file: group(8),
    } as CporFileAccountData} />);
    expect(screen.getAllByRole('row').slice(1).map((r) => r.textContent)).toEqual([
      expect.stringMatching(/^Ready to load5550/), expect.stringMatching(/^Held cases2220/),
      expect.stringMatching(/^Left out: a name was ignored1110/), expect.stringMatching(/^Whole file8880/),
    ]);
  });

  it('exports names a spreadsheet cannot run', () => {
    expect(cporNamesCsv([{ token: '=1+1', row_count: 2, total_units: 3, plan_class: 'no_match', case_codes: ['A', 'B'] }]))
      .toBe('Name,Rows,Units,Value,Plan class,Cases\r\n"\'=1+1",2,3,"","no_match","A; B"');
  });
});
