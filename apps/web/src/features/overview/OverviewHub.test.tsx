import { ThemeProvider, createTheme } from '@mui/material/styles';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { OverviewHub, overviewCardHeight } from './OverviewHub';

const theme = createTheme();

type Box = { x: number; y: number; w: number; h: number };
type GridProps = { items: { key: string; box: Box }[]; editable: boolean; onChange: (next: { key: string; box: Box }[]) => void; render: (key: string) => unknown };

const queryByKey = vi.hoisted(() => ({
  brief: { isLoading: false, isError: false, data: null as null | { signals: unknown[]; signal_count?: number; as_of?: string } },
  dashboards: { isLoading: false, isError: false, data: null as null | { items: unknown[] } },
  catalog: { isLoading: false, isError: false, data: { metrics: [] as unknown[] } },
  reports: { isLoading: false, isError: false, data: null as null | { items: unknown[]; count: number } },
  grid: { isLoading: false, isError: false, data: null as null | { key: string; value: unknown; updated_at: string | null } },
  me: { id: '7', tenant_id: 't1', role: 'admin', job: 'account_manager', my_accounts: { assigned_count: 0, filter_on: false } },
  lastGrid: null as null | GridProps,
}));

const api = vi.hoisted(() => ({
  put: vi.fn(async (_url: string, body: unknown) => ({ key: 'dashboard.home.grid', value: (body as { value: unknown }).value, updated_at: 'now' })),
  get: vi.fn(),
  post: vi.fn(),
  del: vi.fn(),
  patch: vi.fn(),
}));

vi.mock('@/lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api')>();
  return { ...actual, apiPut: api.put, apiGet: api.get, apiPost: api.post, apiDelete: api.del, apiPatch: api.patch };
});

vi.mock('./useClientReady', () => ({
  useClientReady: () => true,
}));

vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useSearchParams: () => ({ get: () => null }),
}));

vi.mock('@/features/dashboards/DashboardWidgetCard', () => ({
  DashboardWidgetCard: ({ widget, catalog, presentation, dragHandle, ctx }: { widget: { id: number; title: string }; catalog?: unknown; presentation?: string; dragHandle?: boolean; ctx?: { window: { from: string; to: string } | null; onSelect?: unknown } }) => (
    <div
      data-testid="widget-card"
      data-widget={widget.id}
      data-window={ctx?.window ? `${ctx.window.from}..${ctx.window.to}` : 'all'}
      data-selectable={ctx?.onSelect ? 'yes' : 'no'}
      data-catalog={catalog === undefined ? 'loading' : catalog === null ? 'none' : 'ready'}
      data-presentation={presentation ?? 'card'}
      data-drag={dragHandle ? 'on' : 'off'}
    >
      {widget.title}
    </div>
  ),
}));

// The real grid needs a measured width (jsdom has none): draw each box with its position, and keep the props so a
// test can drag or resize the way react-grid-layout reports it (onChange with every box).
vi.mock('@/features/dashboards/DashboardGrid', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/features/dashboards/DashboardGrid')>();
  return {
    ...actual,
    LayoutGrid: (props: GridProps) => {
      queryByKey.lastGrid = props;
      return (
        <div data-testid="layout-grid" data-editable={String(props.editable)}>
          {props.items.map((it) => (
            <div key={it.key} data-testid={`grid-item-${it.key}`} data-box={JSON.stringify(it.box)}>
              {props.render(it.key) as never}
            </div>
          ))}
        </div>
      );
    },
  };
});

vi.mock('@/features/overview/StartWorkPanel', () => ({
  StartWorkPanel: () => (
    <div data-testid="start-work">
      <a href="/admin/imports?unified=1" data-testid="start-work-create-lineup">
        Import a lineup
      </a>
    </div>
  ),
}));

vi.mock('./StockHealthPanel', () => ({
  StockHealthPanel: () => <div data-testid="stock-health">Stock health</div>,
}));

vi.mock('@tanstack/react-query', () => ({
  useQueryClient: () => ({ invalidateQueries: vi.fn(), setQueryData: vi.fn() }),
  useMutation: ({ mutationFn, onSuccess }: { mutationFn: (v: unknown) => Promise<unknown>; onSuccess?: (r: unknown) => void }) => ({
    mutate: (v: unknown, opts?: { onSuccess?: (r: unknown) => void }) =>
      Promise.resolve(mutationFn(v)).then((r) => {
        onSuccess?.(r);
        opts?.onSuccess?.(r);
      }),
    reset: vi.fn(),
    isPending: false,
    isError: false,
  }),
  useQuery: ({ queryKey }: { queryKey: unknown[] }) => {
    if (queryKey[0] === 'auth' && queryKey[1] === 'me') return { data: queryByKey.me, isLoading: false, isError: false };
    if (queryKey[0] === 'brief') return queryByKey.brief;
    if (queryKey[0] === 'dashboards' && queryKey[1] === 'templates') return { isLoading: false, isError: false, data: { items: [] } };
    if (queryKey[0] === 'dashboards') return queryByKey.dashboards;
    if (queryKey[0] === 'semantics-catalog') return queryByKey.catalog;
    if (queryKey[0] === 'saved-reports') return queryByKey.reports;
    if (queryKey[0] === 'me' && queryKey[queryKey.length - 1] === 'dashboard.home.grid') return queryByKey.grid;
    return { isLoading: false, isError: false, data: null };
  },
}));

function renderHub() {
  return render(
    <ThemeProvider theme={theme}>
      <OverviewHub />
    </ThemeProvider>,
  );
}

const boxOf = (key: string): Box => JSON.parse(screen.getByTestId(`grid-item-${key}`).getAttribute('data-box') ?? 'null');

let nextId = 100;
/** A breakdown each visual suits, so a v1 fixture widget draws the visual it was saved with. */
const GRAINS: Record<string, string[]> = { line: ['period'], area: ['period'], bar: ['period'], hbar: ['customer'], table: ['customer', 'product'] };
function w(visual: string, extra: Record<string, unknown> = {}) {
  const id = nextId++;
  return { id, dashboard_id: 1, title: `${visual} ${id}`, visual, metric_key: 'm', grains: GRAINS[visual] ?? [], filters: {}, period_grain: null, layout_json: null, saved_report_id: null, sort_order: id, ...extra };
}
const withTarget = (extra: Record<string, unknown> = {}) =>
  w('kpi', { definition_v2: { v: 1, query: { measures: ['m'] }, display: { target: { value: 100, direction: 'at_least' } } }, ...extra });
const board = (widgets: unknown[]) => ({ isLoading: false, isError: false, data: { items: [{ id: 1, name: 'Board', widgets }] } });

describe('OverviewHub', () => {
  beforeEach(() => {
    api.put.mockClear();
    queryByKey.lastGrid = null;
    queryByKey.grid = { isLoading: false, isError: false, data: null };
    queryByKey.brief = {
      isLoading: false,
      isError: false,
      data: {
        signal_count: 2,
        as_of: '2026-11-01T12:03:19.558548+00:00',
        signals: [
          {
            id: 'cover_breach',
            rank: 1,
            severity: 'stop',
            title: 'Cover breaches',
            detail: 'pairs under 2w',
            meta: '12',
            meta_hot: true,
            action_label: 'Open cover',
            action_href: '/stock?lens=cover',
          },
          {
            id: 'import_ok',
            rank: 2,
            severity: 'ok',
            title: 'Imports applied',
            detail: 'DSI job 12',
            meta: '1',
            meta_hot: false,
            action_label: 'Imports',
            action_href: '/admin/imports',
          },
        ],
      },
    };
    queryByKey.dashboards = { isLoading: false, isError: false, data: { items: [] } };
    queryByKey.catalog = { isLoading: false, isError: false, data: { metrics: [] } };
    queryByKey.reports = { isLoading: false, isError: false, data: { items: [], count: 0 } };
  });

  it('has an h1 Dashboard with one line of period, account scope and data date', () => {
    renderHub();
    expect(screen.getByRole('heading', { level: 1, name: 'Dashboard' })).toBeInTheDocument();
    const line = screen.getByTestId('overview-header-line');
    expect(line).toHaveTextContent('All time');
    expect(line).toHaveTextContent('All accounts your role allows');
    expect(line).toHaveTextContent('data as of 2026-11-01');
    expect(line).not.toHaveTextContent('12:03');
  });

  it("runs under the home dashboard's saved date preset and says the range in words in the header (decision E)", () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date(2026, 11, 1, 9, 0, 0));
    try {
      queryByKey.dashboards = {
        isLoading: false,
        isError: false,
        data: {
          items: [
            {
              id: 4,
              name: 'Account manager',
              visibility: 'personal',
              widgets: [{ id: 31, dashboard_id: 4, title: 'Units', visual: 'line', metric_key: 'm', grains: ['period'], filters: {}, period_grain: 'week', layout_json: null, saved_report_id: null, sort_order: 0 }],
              filters_json: { date: { preset: 'last_13_weeks', from: null, to: null }, compare: 'previous_period' },
            },
          ],
        },
      };
      renderHub();
      expect(screen.getByTestId('overview-header-line')).toHaveTextContent('Last 13 weeks · 2 Sep – 1 Dec 2026');
      // Each widget runs under that window, as on /dashboards; home has no chips, so a click does not filter.
      const card = screen.getAllByTestId('widget-card').find((el) => el.getAttribute('data-widget') === '31')!;
      expect(card).toHaveAttribute('data-window', '2026-09-02..2026-12-01');
      expect(card).toHaveAttribute('data-selectable', 'no');
    } finally {
      vi.useRealTimers();
    }
  });

  it('composes controls, the target row, one grid with the built-in tiles, and Start work at the bottom', () => {
    renderHub();
    expect(screen.getByTestId('overview-job-default')).toBeInTheDocument();
    expect(screen.getByTestId('overview-add-tile')).toHaveAttribute('href', '/dashboards');
    expect(screen.queryByTestId('overview-dashboard-columns')).toBeNull();
    expect(screen.queryByText(/Charts per row/i)).toBeNull();
    // No right-hand column any more: attention, stock and pinned are tiles in the one grid.
    expect(screen.queryByTestId('overview-body')).toBeNull();
    const grid = screen.getByTestId('layout-grid');
    expect(within(grid).getByTestId('attention-zone')).toBeInTheDocument();
    expect(within(grid).getByTestId('stock-health')).toBeInTheDocument();
    expect(within(grid).getByTestId('pinned-reports')).toBeInTheDocument();
    expect(screen.getByText(/Open Chart builder/i)).toBeInTheDocument();
    expect(screen.getByText(/No dashboard yet/i)).toBeInTheDocument();
    expect(screen.queryByText(/lab fixture/i)).toBeNull();
    expect(screen.getByTestId('overview-all-reports')).toHaveAttribute('href', '/reports');
    const start = screen.getByTestId('start-work');
    expect(start.compareDocumentPosition(grid) & Node.DOCUMENT_POSITION_PRECEDING).toBeTruthy();
    expect(screen.getByTestId('start-work-create-lineup')).toHaveAttribute('href', '/admin/imports?unified=1');
  });

  it("Needs attention lists each item with its rank, a severity mark, the full text and one tonal action named by the API (board F)", () => {
    renderHub();
    const item = screen.getByTestId('attention-item-cover_breach');
    expect(item).toHaveTextContent('1');
    expect(within(item).getByRole('img', { name: 'Urgent' })).toBeInTheDocument();
    expect(item).toHaveTextContent('Cover breaches');
    expect(item).toHaveTextContent('pairs under 2w');
    const links = within(item).getAllByRole('link');
    expect(links).toHaveLength(1);
    expect(links[0]).toHaveTextContent('Open cover →');
    expect(links[0]).toHaveAttribute('href', '/stock?lens=cover');
    expect(links[0]).toHaveAttribute('data-action-button');
    expect(links[0]).toHaveAccessibleName('Open cover: Cover breaches');
    expect(screen.getByTestId('attention-item-import_ok')).toHaveTextContent('Imports applied');
    expect(screen.getByTestId('attention-footer')).toHaveTextContent('Each action opens the work. Nothing is approved here.');
  });

  it("shows an attention item's owner and age only when one of them is known", () => {
    const base = { severity: 'stop', detail: 'd', meta: null, meta_hot: false, action_label: 'Open', action_href: '/stock' };
    queryByKey.brief = {
      isLoading: false,
      isError: false,
      data: {
        signals: [
          { ...base, id: 'nobody', rank: 1, title: 'No owner, no age', owner_label: null, age_at: null, age_basis: null },
          { ...base, id: 'owned', rank: 2, title: 'Owned', owner_label: 'Stock team', age_at: null, age_basis: null },
        ],
      },
    };
    renderHub();
    expect(screen.queryByTestId('attention-meta-nobody')).toBeNull();
    expect(screen.getByTestId('attention-item-nobody')).not.toHaveTextContent('Unassigned');
    expect(screen.getByTestId('attention-meta-owned')).toHaveTextContent('Stock team · Age unavailable');
  });

  it('numbers Needs attention items in the order shown (urgent first), not by the API rank, which can be 0', () => {
    const base = { detail: 'd', meta: null, meta_hot: false, action_label: 'Open', action_href: '/stock' };
    queryByKey.brief = {
      isLoading: false,
      isError: false,
      data: {
        as_of: '2026-11-01',
        signals: [
          { ...base, id: 'info_first', rank: 0, severity: 'ok', title: 'Info' },
          { ...base, id: 'urgent_zero', rank: 0, severity: 'stop', title: 'Urgent' },
        ],
      },
    };
    renderHub();
    const items = within(screen.getByTestId('attention-items')).getAllByRole('listitem');
    expect(items.map((li) => li.getAttribute('data-testid'))).toEqual(['attention-item-urgent_zero', 'attention-item-info_first']);
    expect(items[0].querySelector('span')).toHaveTextContent(/^1$/);
    expect(items[1].querySelector('span')).toHaveTextContent(/^2$/);
  });

  it("lists only this user's pinned reports and does not print a metric key", () => {
    queryByKey.reports = {
      isLoading: false,
      isError: false,
      data: {
        count: 2,
        items: [
          { id: 1, name: 'Weekly cover', visibility: 'personal', overview_pinned: true },
          { id: 2, name: 'Hidden report', visibility: 'published', overview_pinned: false },
        ],
      },
    };
    renderHub();
    expect(screen.getByText('Weekly cover')).toBeInTheDocument();
    expect(screen.queryByText('Hidden report')).toBeNull();
    expect(screen.getByTestId('unpin-report-1')).toBeInTheDocument();
    expect(screen.queryByText('sellout_units')).toBeNull();
  });

  it('puts up to three target KPIs in the target row as tiles; a fourth goes to the grid; nothing is hidden', () => {
    const ts = [withTarget(), withTarget(), withTarget(), withTarget()];
    const plain = w('kpi');
    queryByKey.dashboards = board([...ts, plain]);
    renderHub();
    const row = screen.getByTestId('overview-target-row');
    const inRow = within(row).getAllByTestId('widget-card');
    expect(inRow.map((c) => Number(c.getAttribute('data-widget')))).toEqual(ts.slice(0, 3).map((t) => t.id));
    for (const c of inRow) expect(c).toHaveAttribute('data-presentation', 'tile');
    expect(within(row).queryByTestId('overview-add-target')).toBeNull();
    const grid = screen.getByTestId('layout-grid');
    expect(within(grid).getAllByTestId('widget-card').map((c) => Number(c.getAttribute('data-widget')))).toEqual([ts[3].id, plain.id]);
  });

  it('with fewer than three targets the row ends with one Add a target tile', () => {
    queryByKey.dashboards = board([withTarget(), w('line')]);
    renderHub();
    const row = screen.getByTestId('overview-target-row');
    expect(within(row).getAllByTestId('widget-card')).toHaveLength(1);
    expect(within(row).getByTestId('overview-add-target')).toHaveAttribute('href', '/dashboards/targets');
  });

  it('with no targets the row is one slim line, not an empty box', () => {
    queryByKey.dashboards = board([w('line')]);
    renderHub();
    const row = screen.getByTestId('overview-target-row');
    expect(row).toHaveAttribute('data-targets', '0');
    expect(within(row).getByTestId('overview-no-targets')).toHaveTextContent('No targets yet · Add a target →');
    expect(within(row).getByTestId('overview-add-target')).toHaveAttribute('href', '/dashboards/targets');
    expect(within(row).queryByTestId('widget-card')).toBeNull();
  });

  it('lays every widget out by the default arrangement when the person has saved none', () => {
    const line = w('line');
    const area = w('area');
    const table = w('table');
    queryByKey.dashboards = board([line, area, table]);
    renderHub();
    expect(boxOf('attention')).toMatchObject({ x: 0, w: 12 });
    expect(boxOf(`w:${line.id}`)).toMatchObject({ x: 0, w: 6 });
    expect(boxOf(`w:${area.id}`)).toMatchObject({ x: 6, w: 6 });
    expect(boxOf(`w:${table.id}`)).toMatchObject({ w: 12 });
    expect(boxOf('stock')).toMatchObject({ w: 8 });
    expect(boxOf('pinned')).toMatchObject({ x: 8, w: 4 });
    // View mode: no grips.
    expect(screen.getByTestId('layout-grid')).toHaveAttribute('data-editable', 'false');
    for (const c of screen.getAllByTestId('widget-card')) expect(c).toHaveAttribute('data-drag', 'off');
  });

  it("shows the person's saved arrangement", () => {
    const line = w('line');
    queryByKey.dashboards = board([line]);
    queryByKey.grid = {
      isLoading: false,
      isError: false,
      data: { key: 'dashboard.home.grid', updated_at: 'x', value: { v: 1, dashboards: { '1': { [`w:${line.id}`]: { x: 0, y: 0, w: 12, h: 10 }, attention: { x: 0, y: 10, w: 12, h: 6 } } } } },
    };
    renderHub();
    expect(boxOf(`w:${line.id}`)).toEqual({ x: 0, y: 0, w: 12, h: 10 });
    expect(boxOf('attention')).toEqual({ x: 0, y: 10, w: 12, h: 6 });
  });

  it('a content tile follows its content unless the person sized it; a height they set wins', () => {
    const kpi = w('kpi', { layout_json: { x: 0, y: 0, w: 12, h: 8 } });
    queryByKey.dashboards = board([kpi]);
    queryByKey.grid = {
      isLoading: false,
      isError: false,
      data: { key: 'dashboard.home.grid', updated_at: 'x', value: { v: 1, dashboards: { '1': { attention: { x: 0, y: 0, w: 12, h: 9, sized: true }, [`w:${kpi.id}`]: { x: 0, y: 9, w: 4, h: 8 } } } } },
    };
    renderHub();
    expect(boxOf('attention')).toEqual({ x: 0, y: 0, w: 12, h: 9, sized: true });
    // Not sized by the person: the KPI takes its content height (here the first guess, nothing measured in jsdom).
    expect(boxOf(`w:${kpi.id}`)).toMatchObject({ x: 0, y: 9, w: 4, h: 3 });
  });

  it('a KPI without a target is a third-width tile at its content height, not widened to the row', () => {
    const kpi = w('kpi', { layout_json: { x: 0, y: 0, w: 12, h: 8 } });
    queryByKey.dashboards = board([kpi]);
    renderHub();
    expect(boxOf(`w:${kpi.id}`)).toMatchObject({ x: 0, w: 4, h: 3 });
  });

  it('edit mode: grips appear, a drag and a resize are kept, Done saves only to my own UI layout', async () => {
    const line = w('line', { layout_json: { x: 0, y: 0, w: 6, h: 8 } });
    const bar = w('bar', { layout_json: { x: 6, y: 0, w: 6, h: 8 } });
    queryByKey.dashboards = board([line, bar]);
    renderHub();
    expect(screen.queryByTestId('overview-tidy-up')).toBeNull();
    fireEvent.click(screen.getByTestId('overview-edit-layout'));
    expect(screen.getByTestId('layout-grid')).toHaveAttribute('data-editable', 'true');
    for (const c of screen.getAllByTestId('widget-card')) expect(c).toHaveAttribute('data-drag', 'on');
    expect(screen.getByTestId('home-tile-drag-attention')).toBeInTheDocument();
    expect(screen.getByTestId('overview-tidy-up')).toBeInTheDocument();
    expect(screen.getByTestId('overview-reset-layout')).toHaveTextContent('Reset to job default');

    const items = queryByKey.lastGrid!.items;
    act(() => {
      // A drag (the bar to the left of the line) and a resize (the line wider), reported as react-grid-layout does.
      queryByKey.lastGrid!.onChange(items.map((it) =>
        it.key === `w:${bar.id}` ? { key: it.key, box: { ...it.box, x: 0 } } : it.key === `w:${line.id}` ? { key: it.key, box: { ...it.box, x: 0, y: it.box.y + 8, w: 12 } } : it,
      ));
    });
    expect(boxOf(`w:${bar.id}`).x).toBe(0);
    expect(boxOf(`w:${line.id}`).w).toBe(12);

    await act(async () => {
      fireEvent.click(screen.getByTestId('overview-done-editing'));
    });
    expect(api.put).toHaveBeenCalledTimes(1);
    const [url, body] = api.put.mock.calls[0] as [string, { value: { v: number; dashboards: Record<string, Record<string, Box>> } }];
    expect(url).toBe('/api/v1/me/ui-layout/dashboard.home.grid');
    expect(body.value.v).toBe(1);
    expect(body.value.dashboards['1'][`w:${line.id}`].w).toBe(12);
    expect(body.value.dashboards['1'][`w:${bar.id}`].x).toBe(0);
    expect(Object.keys(body.value.dashboards['1']).sort()).toEqual(['attention', 'pinned', 'stock', `w:${bar.id}`, `w:${line.id}`].sort());
    // Never the dashboard's own widget layout (the job default's starting arrangement).
    expect(api.patch).not.toHaveBeenCalled();
    for (const [u] of api.put.mock.calls) expect(String(u)).not.toMatch(/\/api\/v1\/dashboards\//);
    expect(screen.getByTestId('layout-grid')).toHaveAttribute('data-editable', 'false');
  });

  it('Tidy up sorts by kind; a line and a bar chart each fill a row of their own', () => {
    const table = w('table');
    const bar = w('bar');
    const line = w('line');
    queryByKey.dashboards = board([table, bar, line]);
    renderHub();
    fireEvent.click(screen.getByTestId('overview-edit-layout'));
    fireEvent.click(screen.getByTestId('overview-tidy-up'));
    const lineBox = boxOf(`w:${line.id}`);
    const barBox = boxOf(`w:${bar.id}`);
    const tableBox = boxOf(`w:${table.id}`);
    // Line, then the bar below it (they never share a row), then the table, then stock.
    expect(lineBox).toMatchObject({ x: 0, w: 12 });
    expect(barBox).toMatchObject({ x: 0, w: 12 });
    expect(barBox.y).toBeGreaterThan(lineBox.y);
    expect(tableBox).toMatchObject({ x: 0, w: 12 });
    expect(tableBox.y).toBeGreaterThan(barBox.y);
    expect(boxOf('stock').y).toBeGreaterThan(tableBox.y);
  });

  it("Reset to job default clears this dashboard's saved layout and keeps the others", async () => {
    const line = w('line');
    queryByKey.dashboards = board([line]);
    queryByKey.grid = {
      isLoading: false,
      isError: false,
      data: { key: 'dashboard.home.grid', updated_at: 'x', value: { v: 1, dashboards: { '1': { [`w:${line.id}`]: { x: 0, y: 0, w: 12, h: 10 } }, '9': { stock: { x: 0, y: 0, w: 6, h: 6 } } } } },
    };
    renderHub();
    fireEvent.click(screen.getByTestId('overview-edit-layout'));
    await act(async () => {
      fireEvent.click(screen.getByTestId('overview-reset-layout'));
    });
    const [url, body] = api.put.mock.calls[0] as [string, { value: { dashboards: Record<string, unknown> } }];
    expect(url).toBe('/api/v1/me/ui-layout/dashboard.home.grid');
    expect(Object.keys(body.value.dashboards)).toEqual(['9']);
    // The grid now shows the default arrangement.
    expect(boxOf('attention')).toMatchObject({ x: 0, y: 0, w: 12 });
  });

  it('gives every phone card a definite height from its grid rows, within a readable range', () => {
    expect(overviewCardHeight(10)).toBe(10 * 36 + 9 * 8);
    expect(overviewCardHeight(undefined)).toBe(8 * 36 + 7 * 8);
    expect(overviewCardHeight(1)).toBe(220);
    expect(overviewCardHeight(60)).toBe(520);
  });

  it('hands each widget card the v2 catalog state, so a v2 widget is not a skeleton for ever', () => {
    queryByKey.dashboards = board([w('line')]);
    renderHub();
    // The query mock answers an unknown key with data null: that is "no v2 catalog", not "loading".
    expect(screen.getByTestId('widget-card')).toHaveAttribute('data-catalog', 'none');
  });
});
