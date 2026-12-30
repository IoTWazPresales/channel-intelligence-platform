import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

import { stewardWriteAccess, useStewardWriteAccess } from '@/features/shell/stewardAccess';
import { apiGet, apiPost } from '@/lib/api';

import { cporNamesCsv } from './CporNamesExport';
import { CporPaymentImportJobResolutionSection } from './CporPaymentImportJobResolutionSection';

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  apiGet: vi.fn(),
  apiPost: vi.fn(),
}));
vi.mock('@/features/shell/stewardAccess', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/features/shell/stewardAccess')>()),
  useStewardWriteAccess: vi.fn(),
}));

const JOB = '/api/v1/cpor/payment-evidence/jobs/7';
type Entity = 'customer' | 'distributor' | 'case';
type Suggested = { dim_id: number; label: string; score: number; reason: string; support?: string };
type Name = {
  id: number; entity: Entity; token: string; rows: number; amounts: Record<string, number>;
  state: 'open' | 'done' | 'ignored'; plan_class: string; band?: string; suggestions: Suggested[];
};
type Body = Record<string, unknown> & { action: string; candidate_ids: number[] };

const name = (id: number, entity: Entity, token: string, more: Partial<Name> = {}): Name => ({
  id, entity, token, rows: 2, amounts: { USD: 100 }, state: 'open', plan_class: 'no_match', suggestions: [], ...more,
});
const medium = (id: number, token: string, target: number): Name => name(id, 'customer', token, {
  plan_class: 'needs_review', band: 'medium',
  suggestions: [{ dim_id: target, label: `${token} (Pty) Ltd`, score: 0.9, reason: 'fuzzy_90', support: 'Customer of 3 of the 3 linked case(s)' }],
});

/** Answers like the payment endpoints and keeps which names are open or ignored. */
class Server {
  posts: Array<{ path: string; body: Body }> = [];
  checks: Array<Record<string, unknown>> = [];
  constructor(public names: Name[], public channels = ['Retail', 'Online']) {}

  of = (entity: Entity) => this.names.filter((n) => n.entity === entity && n.state === 'open').map((n) => ({
    id: n.id, entity, token: n.token, status: 'unresolved', row_count: n.rows, amounts: n.amounts, plan_class: n.plan_class,
    confidence_band: n.band, suggestions: n.suggestions, case_codes: ['C-1'], total_units: null, total_reported_value: null,
    ...(entity === 'case' ? { payment_customers: ['Acme Retail'], window_start: '2026-01-03', window_end: '2026-02-09' } : {}),
  }));

  get = async (path: string) => {
    if (path.startsWith(`${JOB}/summary`)) {
      const open = { customer: this.of('customer'), distributor: this.of('distributor'), case: this.of('case') };
      const group = (rows: number, usd: number, zar = 0) => ({ rows, cases: rows, amounts: { USD: usd, ZAR: zar } });
      return {
        id: 7, stage: 'validated', status: 'completed', revision: String(this.posts.length), plan: { summary: {}, rows: [] },
        candidate_snapshot: open, unresolved_counts: Object.fromEntries(Object.entries(open).map(([k, v]) => [k, v.length])),
        case_channels: this.channels,
        payment_checks: this.checks,
        file_account: {
          with_case: group(3, 300, 50), new_case: group(0, 0), without_case: group(2, 200), ignored: group(1, 10),
          no_case_id: group(0, 0), repeated: group(0, 0), file: group(6, 510, 50),
        },
        ignored: {
          names: this.names.filter((n) => n.state === 'ignored').map((n) => ({
            id: n.id, entity: n.entity, token: n.token, row_count: n.rows, case_count: 1, total_units: 0, total_support: 0,
            amounts: n.amounts, by: 'Steward One', at: '2026-12-29T08:00:00+00:00', notes: null,
          })),
        },
      };
    }
    if (path.startsWith(`${JOB}/matched-names`)) {
      return { names: [{
        key: 'k1', id: 1, entity: 'case', token: 'C-7', target_id: 70, target: 'C-7>C-8', row_count: 5, how: 'whole_name',
        level: 'high', by: 'Steward One', at: '2026-12-29T08:00:00+00:00',
      }] };
    }
    if (path.includes('/payment-evidence/overlay')) return { focus_rows: [] };
    return { items: [] };
  };

  post = async (path: string, body: Body) => {
    this.posts.push({ path, body });
    if (path.endsWith('/payment-checks')) {
      this.checks = this.checks.map((c) => ({ ...c, decided: { choice: 'keep', by: 'Steward One', at: '2026-12-31T08:00:00+00:00' } }));
      return { decided: 1 };
    }
    if (path.endsWith('/undo-preview')) {
      return {
        results: [{ key: 'k1', ok: true, entity: 'case', token: 'C-7', target: 'C-7>C-8', row_count: 2, stay_loaded: 3, stay_other: 0, remembered: false, detail: null }],
        totals: { ok_count: 1, not_ok_count: 0, rows: 2, stay_loaded: 3, stay_other: 0, remembered: 0 },
      };
    }
    if (path.endsWith('/bulk-map-token')) {
      const tokens = (body.reviewed as Array<{ token: string }>).map((r) => r.token);
      this.names.filter((n) => tokens.includes(n.token)).forEach((n) => { n.state = 'done'; });
      return { updated: tokens.length };
    }
    const mine = body.candidate_ids.map((id) => this.names.find((n) => n.id === id)!);
    const outcome = { ignore: 'ignored', restore: 'restored', create_case: 'created' }[body.action] ?? 'mapped';
    if (path.endsWith('steward-bulk-apply')) {
      mine.forEach((n) => { n.state = outcome === 'ignored' ? 'ignored' : outcome === 'restored' ? 'open' : 'done'; });
    }
    return {
      import_job_id: 7, action: body.action, applied: mine.length, failed: 0,
      results: mine.map((n) => ({ candidate_id: n.id, entity_type: n.entity, token: n.token, ok: true, row_count: n.rows, amounts: n.amounts, outcome })),
      totals: {
        ok_count: mine.length,
        ...(['ignore', 'restore'].includes(body.action)
          ? { effect: { rows: 4, rows_stay_out: 0, cases: 2, amounts: { USD: 1250.5, ZAR: 300 }, payments_in_cip: 1 } } : {}),
      },
    };
  };

  applied = () => this.posts.filter((p) => p.path.endsWith('steward-bulk-apply')).map((p) => p.body);
}

async function show(server: Server, tab: Entity = 'customer', focusCode?: string, role: 'steward' | 'planner' = 'steward') {
  vi.mocked(useStewardWriteAccess).mockReturnValue(stewardWriteAccess(role));
  vi.mocked(apiGet).mockImplementation(server.get as never);
  vi.mocked(apiPost).mockImplementation(server.post as never);
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  render(
    <QueryClientProvider client={qc}><CporPaymentImportJobResolutionSection importJobId={7} focusCode={focusCode} /></QueryClientProvider>
  );
  const user = userEvent.setup({ delay: null });
  if (!focusCode) await user.click(await screen.findByTestId(`cpor-payment-tab-${tab}`));
  await screen.findAllByText(server.of(tab)[0]!.token);
  return user;
}

const row = (token: string) => screen.queryAllByText(token).map((e) => e.closest('tr')).find(Boolean) ?? null;
const menu = async (user: ReturnType<typeof userEvent.setup>) => {
  fireEvent.mouseDown(within(screen.getByTestId('cpor-bulk-form')).getByRole('combobox', { name: 'Action' }));
  const options = within(await screen.findByRole('listbox')).getAllByRole('option').map((o) => o.getAttribute('data-value')).filter(Boolean);
  await user.keyboard('{Escape}');
  return options;
};
const ACTIONS = {
  customer: ['map_customer', 'create_provisional_customer', 'ignore'],
  distributor: ['map_distributor', 'create_provisional_distributor', 'ignore'],
  case: ['map_case', 'create_case', 'ignore'],
};

describe('CPOR payment matching', () => {
  beforeEach(() => vi.clearAllMocks());

  it.each(['customer', 'distributor', 'case'] as const)(
    'offers every %s action in the row, for ticked names and in the drawer', async (entity) => {
      const user = await show(new Server([name(1, entity, 'Name A'), name(2, entity, 'Name B')]), entity);
      for (const what of ['map', 'create', 'ignore']) {
        expect(screen.getByTestId(`cpor-historical-row-${what}-1`)).toBeEnabled();
      }
      for (const id of ['cpor-bulk-map-open', 'cpor-bulk-provisional-open', 'cpor-bulk-ignore-open', 'cpor-plan-select-visible-ready',
        'cpor-resolution-plan-apply-selected', 'cpor-resolution-plan-apply-all', 'cpor-names-export', 'cpor-matched-toggle']) {
        expect(screen.getByTestId(id)).toBeInTheDocument();
      }
      await user.click(within(row('Name A')!).getByRole('checkbox'));
      await user.click(screen.getByTestId('cpor-bulk-map-open'));
      expect(await menu(user)).toEqual(ACTIONS[entity]);
      await user.click(screen.getByTestId('cpor-bulk-cancel'));
      await user.click(screen.getByTestId('cpor-historical-row-ignore-1'));
      expect(within(await screen.findByTestId('cpor-historical-candidate-steward-drawer'))
        .getByTestId('cpor-historical-drawer-map')).toBeInTheDocument();
      expect(await menu(user)).toEqual(ACTIONS[entity]);
    }, 20000
  );

  it('has no product tab, and shows amounts per currency in place of units', async () => {
    await show(new Server([name(1, 'customer', 'ACME', { amounts: { USD: 1250.5, ZAR: 300 } })]));
    expect(screen.queryByText('Products')).not.toBeInTheDocument();
    expect(screen.queryByRole('columnheader', { name: 'Units' })).not.toBeInTheDocument();
    expect(row('ACME')).toHaveTextContent('USD 1,250.50ZAR 300.00');
    const account = within(screen.getByTestId('cpor-payment-file-account'));
    expect(account.getAllByRole('row').map((r) => r.textContent)).toEqual([
      'RowsCase codesUSDZAR', 'With a case33300.0050.00', 'Without a case (can be linked later)22200.000.00',
      'Left out: a name was ignored1110.000.00', 'Whole file66510.0050.00',
    ]);
  });

  it('asks which amount counts when CIP has the payment with another amount, and saves the answer', async () => {
    const server = new Server([name(1, 'customer', 'ACME')]);
    const paid = { currency_code: 'USD', credit_note_id: null, payment_status: 'closed' };
    server.checks = [{
      group: 'pay:C-9:app:A1:1', why: 'other_amount', external_case_code: 'C-9', application_no: 'A1', deduction_no: '1',
      rows: [{ ...paid, line_id: 5, row_number: 12, amount: 70, customer: 'ACME', loads: false }],
      stored: [{ ...paid, id: 3, amount: 100 }], decided: null,
      options: [{ value: 'use:5:3', label: 'Change USD 100.00 in CIP to USD 70.00 (row 12)' }, { value: 'keep', label: 'Keep what is in CIP' }],
    }];
    const user = await show(server);
    const panel = within(screen.getByTestId('cpor-payment-checks'));
    expect(panel.getByText(/1 wait for you. They are not loaded, and CIP keeps what it has/)).toBeInTheDocument();
    expect(panel.getByTestId('cpor-payment-checks-save')).toBeDisabled();
    fireEvent.mouseDown(panel.getByRole('combobox', { name: 'Answer for C-9' }));
    await user.click(await screen.findByRole('option', { name: 'Keep what is in CIP' }));
    await user.click(panel.getByTestId('cpor-payment-checks-save'));
    await waitFor(() => expect(server.posts).toHaveLength(1));
    expect(server.posts[0]).toEqual({
      path: `${JOB}/payment-checks`, body: { revision: '0', decisions: [{ group: 'pay:C-9:app:A1:1', choice: 'keep' }] },
    });
    expect(await panel.findByText(/Answered by Steward One/)).toBeInTheDocument();
    expect(panel.getByText(/All of them are answered/)).toBeInTheDocument();
  });

  it('maps a name with 200 rows in two clicks', async () => {
    const server = new Server([{ ...medium(1, 'ACME', 15), rows: 200 }]);
    const user = await show(server);
    await user.click(screen.getByTestId('cpor-historical-row-map-1'));
    await user.click(await screen.findByTestId('cpor-historical-suggestion-map-15'));
    await waitFor(() => expect(server.applied()).toHaveLength(1));
    expect(server.applied()[0]).toEqual({ action: 'map_customer', candidate_ids: [1], customer_id: 15, expected_rows: { 1: 200 } });
    expect(await screen.findByTestId('cpor-bulk-result')).toHaveTextContent('Mapped 1.');
    expect(row('ACME')).toBeNull();
  });

  it('reviews all Medium names in one step, and leaves the Low ones unticked', async () => {
    const server = new Server([
      { ...medium(3, 'Only Similar', 33), band: 'low' }, medium(1, 'Acme', 11), medium(2, 'Beta', 22),
    ]);
    const user = await show(server);
    await user.click(screen.getByRole('button', { name: 'Review suggestions (3, 2 Medium)' }));
    const dialog = within(await screen.findByTestId('cpor-resolution-plan-apply-all-dialog'));
    expect(dialog.getByRole('button', { name: 'Map confirmed (0)' })).toBeDisabled();
    await user.click(dialog.getByLabelText('Tick all 2 Medium names'));
    expect(dialog.getByLabelText('Confirm Only Similar to Only Similar (Pty) Ltd')).not.toBeChecked();
    await user.click(dialog.getByRole('button', { name: 'Map confirmed (2)' }));
    await waitFor(() => expect(server.posts).toHaveLength(1));
    expect(server.posts[0]).toMatchObject({ path: `${JOB}/bulk-map-token`, body: { entity: 'customer', reviewed: [
      { token: 'Acme', dim_id: 11, row_count: 2 }, { token: 'Beta', dim_id: 22, row_count: 2 },
    ] } });
    expect(row('Only Similar')).not.toBeNull();
  });

  it('says what an ignore leaves out per currency before it is confirmed, then brings it back', async () => {
    const server = new Server([name(1, 'case', 'C-9'), name(2, 'case', 'C-10')]);
    const user = await show(server, 'case');
    await user.click(screen.getByTestId('cpor-historical-row-ignore-1'));
    await user.click(screen.getByTestId('cpor-bulk-preview'));
    const dialog = within(await screen.findByRole('dialog'));
    expect(dialog.getByTestId('cpor-bulk-effect')).toHaveTextContent(
      '4 payment(s) for 2 case code(s), USD 1,250.50 and ZAR 300.00, are left out of the import.1 of them are already in CIP and stay there.'
    );
    expect(server.applied()).toHaveLength(0);
    await user.click(dialog.getByRole('button', { name: 'Ignore 1' }));
    await waitFor(() => expect(row('C-9')).toBeNull());
    await user.click(await screen.findByTestId('cpor-ignored-toggle'));
    expect(within(screen.getByTestId('cpor-ignored-names')).getByText('USD 100.00')).toBeInTheDocument();
    await user.click(screen.getByTestId('cpor-ignored-restore-1'));
    await user.click(await screen.findByRole('button', { name: 'Bring back 1' }));
    await waitFor(() => expect(server.applied()[1]).toMatchObject({ action: 'restore', candidate_ids: [1] }));
  });

  it('asks for the channel of new cases, and only when there is a choice', async () => {
    const server = new Server([name(1, 'case', 'C-9'), name(2, 'case', 'C-10')]);
    const user = await show(server, 'case', undefined, 'planner');
    await user.click(within(row('C-9')!).getByRole('checkbox'));
    await user.click(screen.getByTestId('cpor-bulk-provisional-open'));
    expect(screen.getByTestId('cpor-bulk-preview')).toBeDisabled();
    fireEvent.mouseDown(screen.getByRole('combobox', { name: 'Channel of the new cases' }));
    await user.click(await screen.findByRole('option', { name: 'Online' }));
    await user.click(screen.getByTestId('cpor-bulk-preview'));
    await user.click(await screen.findByRole('button', { name: 'Choose a new case for 1' }));
    await waitFor(() => expect(server.applied()[0]).toMatchObject({ action: 'create_case', candidate_ids: [1], case_channel: 'Online' }));
    expect(row('C-10')).not.toBeNull();
  });

  it('needs no channel when there is one', async () => {
    const server = new Server([name(1, 'case', 'C-9')], ['Retail']);
    const user = await show(server, 'case');
    await user.click(screen.getByTestId('cpor-historical-row-create-1'));
    expect(screen.queryByRole('combobox', { name: 'Channel of the new cases' })).not.toBeInTheDocument();
    await user.click(screen.getByTestId('cpor-bulk-preview'));
    await user.click(await screen.findByRole('button', { name: 'Choose a new case for 1' }));
    await waitFor(() => expect(server.applied()[0]).toMatchObject({ case_channel: 'Retail' }));
  });

  it('shows both cases when two fit, and what the payment is about', async () => {
    const two = [
      { dim_id: 50, label: 'C-9>C-8 · Spring · settled', score: 1, reason: 'Part of a combined case code', support: 'Acme Retail' },
      { dim_id: 51, label: 'C-9>C-7 · active', score: 1, reason: 'Part of a combined case code', support: 'Beta' },
    ];
    const server = new Server([name(1, 'case', 'C-9', { plan_class: 'ambiguous_eligible', band: 'low', suggestions: two })]);
    const user = await show(server, 'case');
    await user.click(screen.getByTestId('cpor-historical-row-map-1'));
    const drawer = within(await screen.findByTestId('cpor-historical-candidate-steward-drawer'));
    expect(drawer.getByText(/C-9>C-8 · Spring/)).toBeInTheDocument();
    expect(drawer.getByTestId('cpor-payment-drawer-about-case')).toHaveTextContent('Acme Retail · 3 Jan 2026 to 9 Feb 2026');
    await user.click(drawer.getByTestId('cpor-historical-suggestion-map-51'));
    await waitFor(() => expect(server.applied()[0]).toMatchObject({ action: 'map_case', case_id: 51, candidate_ids: [1] }));
  });

  it('says how many applied payments stay when a match is undone', async () => {
    const user = await show(new Server([name(1, 'customer', 'ACME')]));
    await user.click(screen.getByTestId('cpor-matched-toggle'));
    await user.click(await screen.findByTestId('cpor-matched-undo-k1'));
    const dialog = within(await screen.findByTestId('cpor-matched-dialog'));
    expect(dialog.getByText('3 rows stay: these payments are already in CIP and stay as they are.')).toBeInTheDocument();
  });

  it('opens on the Cases tab at the code a person came with', async () => {
    await show(new Server([name(1, 'case', 'C-9'), name(2, 'case', 'C-10')]), 'case', 'C-9');
    expect(await screen.findByTestId('cpor-payment-code-focus')).toHaveTextContent('CIP has no payment with this case ID yet.');
    await waitFor(() => expect(row('C-10')).toBeNull());
    expect(row('C-9')).not.toBeNull();
  });

  it('exports one amount column per currency', () => {
    expect(cporNamesCsv([
      { token: 'A', row_count: 2, plan_class: 'no_match', case_codes: ['C-1'], amounts: { USD: 5 } },
      { token: 'B', row_count: 1, plan_class: 'no_match', case_codes: [], amounts: { ZAR: 7 } },
    ])).toBe('"Name","Rows","Amount USD","Amount ZAR","Plan class","Cases"\r\n"A",2,5,"","no_match","C-1"\r\n"B",1,"",7,"no_match",""');
  });
});
