import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

import { apiGet, apiPost } from '@/lib/api';
import { stewardWriteAccess, useStewardWriteAccess } from '@/features/shell/stewardAccess';
import { CporHistoricalImportJobResolutionSection } from './CporHistoricalImportJobResolutionSection';
import type { CporHistoricalSummary } from './cporHistoricalSteward.config';

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  apiGet: vi.fn(),
  apiPost: vi.fn(),
}));
vi.mock('@/features/shell/stewardAccess', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/features/shell/stewardAccess')>()),
  useStewardWriteAccess: vi.fn(),
}));
vi.mock('@/features/background-tasks/backgroundTaskRegistry', () => ({
  registerClientBackgroundTask: vi.fn(),
  finishClientBackgroundTask: vi.fn(),
}));

const JOB = '/api/v1/cpor/historical-import/jobs/42';

/** A server that keeps which names are open, so the screen can only show what a real one would say. */
class Server {
  open = new Map<string, number>();
  reads = 0;
  /** Names a refresh answers with "ready", from the second read on. */
  readyLater = new Set<string>();
  private readGate: Promise<void> | null = null;
  private saveGates = new Map<string, { wait: Promise<void>; go: (e?: Error) => void }>();

  constructor(names: string[]) {
    names.forEach((n, i) => this.open.set(n, 301 + i));
  }

  summary(): CporHistoricalSummary {
    const customer = [...this.open].map(([token, id]) => {
      const ready = this.reads > 1 && this.readyLater.has(token);
      return {
        id, entity: 'customer', token, status: 'unresolved', row_count: 2,
        plan_class: ready ? 'ready_to_map' : 'needs_review',
        suggestions: [{ dim_id: id + 1000, label: `Master of ${token}`, reason: 'prefix_match', score: 0.9 }],
      };
    });
    return {
      id: 42, stage: 'validated', status: 'completed', file_name: 'x.xlsx', staging_count: 20,
      unresolved_counts: { product: 0, customer: customer.length, distributor: 0 },
      cases_ready: 10 - customer.length, cases_blocked: customer.length,
      candidate_snapshot: { product: [], customer, distributor: [] },
      revision: `r-${customer.length}`,
      plan: {
        summary: { total: customer.length, ready: customer.filter((c) => c.plan_class === 'ready_to_map').length },
        rows: customer.map((c) => ({
          candidate_id: c.id, entity: 'customer', token: c.token, row_count: 2,
          ready: c.plan_class === 'ready_to_map', suggested_target_id: c.id + 1000,
          suggested_target_label: `Master of ${c.token}`,
        })),
      },
    };
  }

  /** The next reads answer with what was true when they came in, once released. */
  holdReads() {
    let release!: () => void;
    this.readGate = new Promise((r) => { release = () => { this.readGate = null; r(); }; });
    return release;
  }

  holdSave(token: string) {
    let go!: (e?: Error) => void;
    const wait = new Promise<void>((ok, fail) => { go = (e) => (e ? fail(e) : ok()); });
    this.saveGates.set(token, { wait, go });
    return go;
  }

  get = async (path: string) => {
    if (path.startsWith('/api/v1/catalog/')) return [];
    if (!path.startsWith(`${JOB}/summary`)) throw new Error(`unexpected read ${path}`);
    this.reads += 1;
    const answer = this.summary();
    if (this.readGate) await this.readGate;
    return answer;
  };

  post = async (path: string, body: unknown) => {
    if (path.includes('/steward-bulk-')) {
      const { action, candidate_ids: ids } = body as { action: string; candidate_ids: number[] };
      const names = [...this.open].filter(([, id]) => ids.includes(id));
      if (path.endsWith('apply')) names.forEach(([n]) => this.open.delete(n));
      return {
        import_job_id: 42, action, applied: names.length, failed: 0, totals: { ok_count: names.length },
        results: names.map(([token, id]) => ({
          candidate_id: id, entity_type: 'customer', token, ok: true, row_count: 2, outcome: 'created',
        })),
      };
    }
    const { token, tokens = [token], reviewed } = body as {
      token: string; tokens?: string[]; reviewed?: Array<{ token: string }>;
    };
    if (path.endsWith('apply-async')) throw new Error('The list changed since it was shown.');
    const names = reviewed?.map((r) => r.token) ?? tokens;
    await this.saveGates.get(names[0]!)?.wait;
    names.forEach((n) => this.open.delete(n));
    return { updated: 2 };
  };
}

async function show(server: Server) {
  vi.mocked(apiGet).mockImplementation(server.get as never);
  vi.mocked(apiPost).mockImplementation(server.post as never);
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  render(<QueryClientProvider client={qc}><CporHistoricalImportJobResolutionSection importJobId={42} /></QueryClientProvider>);
  const user = userEvent.setup({ delay: null });
  await user.click(await screen.findByTestId('cpor-historical-tab-customer'));
  return user;
}

const map = async (user: ReturnType<typeof userEvent.setup>, id: number) => {
  await user.click(screen.getByTestId(`cpor-historical-row-map-${id}`));
  await user.click(await screen.findByTestId(`cpor-historical-suggestion-map-${id + 1000}`));
};
const row = (name: string) => screen.queryByText(name)?.closest('tr') ?? null;
const pause = (ms: number) => act(() => new Promise((r) => setTimeout(r, ms)));

describe('CPOR matching without waiting', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(useStewardWriteAccess).mockReturnValue(stewardWriteAccess('steward'));
  });

  it('takes ten quick mappings in a row and refreshes once after the last', async () => {
    const names = Array.from({ length: 12 }, (_, i) => `Shop ${String(i).padStart(2, '0')}`);
    const server = new Server(names);
    server.readyLater.add('Shop 11');
    const user = await show(server);
    await screen.findByText('Shop 00');
    expect(server.reads).toBe(1);
    // The saves return only after the last click, so a slow test machine cannot add a real pause.
    const finish = names.slice(0, 10).map((n) => server.holdSave(n));
    for (let i = 0; i < 10; i += 1) await map(user, 301 + i);
    expect(screen.getAllByText('Saving…')).toHaveLength(10);
    finish.forEach((go) => go());
    await waitFor(() => expect(names.slice(0, 10).filter((n) => row(n))).toEqual([]));
    await waitFor(() => expect(screen.getByTestId('cpor-historical-tab-count-customer')).toHaveTextContent('(2)'));
    await pause(700);
    expect(server.reads).toBe(2);
    // Suggestions and totals came together: the plan has its ready name, the counts the new cases.
    expect(screen.getByTestId('cpor-resolution-plan-apply-all')).toHaveTextContent('(1)');
    expect(screen.getByTestId('cpor-historical-steward-case-counts')).toHaveTextContent('8 case(s) ready');
    expect(screen.queryByTestId('cpor-resolution-plan-refreshing')).not.toBeInTheDocument();
  }, 60000);

  it('locks only the row being saved', async () => {
    const server = new Server(['Shop A', 'Shop B']);
    const user = await show(server);
    await screen.findByText('Shop A');
    const finish = server.holdSave('Shop A');
    await map(user, 301);
    expect(screen.getByTestId('cpor-historical-row-map-301')).toHaveTextContent('Saving…');
    expect(screen.getByTestId('cpor-historical-row-map-301')).toBeDisabled();
    expect(screen.getByTestId('cpor-historical-row-map-302')).toBeEnabled();
    expect(screen.getByTestId('cpor-resolution-plan-apply-all')).toBeDisabled();
    await map(user, 302); // the next one, at once
    await waitFor(() => expect(row('Shop B')).toBeNull());
    expect(row('Shop A')).not.toBeNull();
    finish();
    await waitFor(() => expect(row('Shop A')).toBeNull());
  });

  it('never shows a result from before the latest save', async () => {
    const server = new Server(['Shop A', 'Shop B', 'Shop C']);
    const user = await show(server);
    await screen.findByText('Shop A');
    await map(user, 301);
    await waitFor(() => expect(row('Shop A')).toBeNull());
    const release = server.holdReads();
    await waitFor(() => expect(server.reads).toBe(2)); // knows A, not B
    expect(screen.getByTestId('cpor-resolution-plan-refreshing')).toHaveTextContent('Updating…');
    expect(screen.getByTestId('cpor-historical-row-map-302')).toBeEnabled();
    await map(user, 302);
    await waitFor(() => expect(row('Shop B')).toBeNull());
    release();
    await pause(100);
    expect(row('Shop B')).toBeNull();
    expect(screen.getByTestId('cpor-historical-tab-count-customer')).toHaveTextContent('(3)'); // still the shown list
    await waitFor(() => expect(screen.getByTestId('cpor-historical-tab-count-customer')).toHaveTextContent('(1)'));
    expect(server.reads).toBe(3);
    expect(row('Shop C')).not.toBeNull();
  });

  it('puts a row back with a clear message when its save fails', async () => {
    const server = new Server(['Shop A', 'Shop B']);
    const user = await show(server);
    await screen.findByText('Shop A');
    const finish = server.holdSave('Shop A');
    await map(user, 301);
    await map(user, 302);
    await waitFor(() => expect(row('Shop B')).toBeNull());
    finish(new Error('This selection changed. Refresh the job.'));
    expect(await screen.findByText('Not saved: Shop A. This selection changed. Refresh the job.')).toBeInTheDocument();
    expect(screen.getByTestId('cpor-historical-row-map-301')).toBeEnabled();
    await waitFor(() => expect(server.reads).toBe(2));
    expect(row('Shop A')).not.toBeNull();
    expect(row('Shop B')).toBeNull();
  });

  it('creates a customer while a refresh is running', async () => {
    const server = new Server(['Shop A', 'Shop B']);
    const user = await show(server);
    await screen.findByText('Shop A');
    await map(user, 301);
    const release = server.holdReads();
    await waitFor(() => expect(server.reads).toBe(2));
    await user.click(screen.getByTestId('cpor-historical-row-map-302'));
    const drawer = within(await screen.findByTestId('cpor-historical-candidate-steward-drawer'));
    await user.click(drawer.getByRole('button', { name: 'Create provisional customer…' }));
    await user.click(screen.getByTestId('cpor-bulk-preview'));
    await user.click(await screen.findByRole('button', { name: 'Create 1' }));
    await waitFor(() => expect(apiPost).toHaveBeenCalledWith(
      `${JOB}/steward-bulk-apply`,
      expect.objectContaining({ action: 'create_provisional_customer', candidate_ids: [302], expected_rows: { 302: 2 } })
    ));
    await waitFor(() => expect(row('Shop B')).toBeNull());
    release();
  });

  it('says so and refreshes when Apply all ready is refused because the list is old', async () => {
    const server = new Server(['Shop A', 'Shop B']);
    server.readyLater.add('Shop B');
    const user = await show(server);
    await screen.findByText('Shop A');
    await map(user, 301);
    await waitFor(() => expect(screen.getByTestId('cpor-resolution-plan-apply-all')).toBeEnabled());
    const reads = server.reads;
    await user.click(screen.getByTestId('cpor-resolution-plan-apply-all'));
    await user.click(await screen.findByTestId('cpor-resolution-plan-apply-all-confirm'));
    expect(await screen.findByText('The list changed since it was shown.')).toBeInTheDocument();
    expect(apiPost).toHaveBeenLastCalledWith(
      `${JOB}/resolution-plan/apply-async`, expect.objectContaining({ revision: 'r-1' })
    );
    await waitFor(() => expect(server.reads).toBe(reads + 1));
  });
});
