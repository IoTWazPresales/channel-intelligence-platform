import { fireEvent, screen } from '@testing-library/react';
import { cloneElement, type ReactElement } from 'react';
import { afterAll, beforeAll, describe, expect, it, vi } from 'vitest';

import { setMoneyFormat } from '@/features/settings/moneyFormat';
import { builderCatalog as catalog } from '@/design-lab/fixtures/builder';
import { renderWithProviders } from '@/test-utils/renderWithProviders';

import type { DefinitionV2, V2Response } from './types';
import { gridColumns, V2WidgetBody } from './V2WidgetBody';
import type { TableCol } from './table';

vi.mock('recharts', async (original) => ({
  ...await original<typeof import('recharts')>(),
  ResponsiveContainer: ({ children }: { children: ReactElement<{ width?: number; height?: number }> }) =>
    <div>{cloneElement(children, { width: 640, height: 320 })}</div>,
}));
vi.mock('@/components/EnterpriseDataGrid', () => ({
  EnterpriseDataGrid: ({ rowData, columnDefs }: { rowData: unknown[]; columnDefs: Array<{ headerName: string }> }) =>
    <div data-testid="grid-boundary">{columnDefs.map((c) => c.headerName).join(' | ')}<output>{JSON.stringify(rowData)}</output></div>,
}));

const measures = ['cpor.support_usd', 'cpor.delivery_rate'];
const def: DefinitionV2 = { v: 1, query: { measures, breakdowns: ['customer'] } };
const result: V2Response = {
  ok: true,
  columns: [
    { id: 'customer', kind: 'breakdown', label: 'Customer', fields: ['customer_id', 'customer_name'] },
    { id: measures[0], kind: 'measure', label: 'Support USD', fields: [measures[0]], unit: 'usd' },
    { id: measures[1], kind: 'measure', label: 'Delivery rate', fields: [measures[1]], unit: 'ratio' },
  ],
  rows: [
    { customer_id: 1, customer_name: 'Kestrel', [measures[0]]: -10, [measures[1]]: 0.25 },
    { customer_id: 2, customer_name: 'Marula', [measures[0]]: 0, [measures[1]]: 0 },
    { customer_id: 3, customer_name: 'Missing', [measures[0]]: null, [measures[1]]: 0.5 },
  ],
  totals: {}, truncated: false, refusals: [],
};

describe('v2 widget rendering', () => {
  // Reduced motion draws the final stroke at once; mid-animation recharts rewrites stroke-dasharray.
  const realMatchMedia = window.matchMedia;
  beforeAll(() => {
    setMoneyFormat({ locale: 'en-ZA', primaryCurrency: 'ZAR' });
    window.matchMedia = ((query: string) => ({
      matches: query.includes('prefers-reduced-motion'), media: query, onchange: null,
      addEventListener: () => {}, removeEventListener: () => {}, addListener: () => {}, removeListener: () => {}, dispatchEvent: () => false,
    })) as typeof window.matchMedia;
  });
  afterAll(() => { window.matchMedia = realMatchMedia; });

  it.each(['line', 'area', 'bar'] as const)('renders an actual dashed previous series for %s with bucket dates in the accessible table', (visual) => {
    const d: DefinitionV2 = { v: 1, query: { measures: [measures[0]], breakdowns: ['period'], period: { grain: 'month' } }, display: { compare: true } };
    const columns: V2Response['columns'] = [
      { id: 'period', kind: 'breakdown', label: 'Period', fields: ['bucket_key', 'bucket_start', 'bucket_end'] },
      { id: measures[0], kind: 'measure', label: 'Support USD', fields: [measures[0]], unit: 'usd' },
    ];
    const c = { ...result, columns, rows: ['2026-04', '2026-05'].map((k) => ({ bucket_key: k, bucket_start: `${k}-01`, bucket_end: `${k}-30`, [measures[0]]: 500 })) };
    const p = { ...c, rows: ['2026-01', '2026-02'].map((k) => ({ bucket_key: k, bucket_start: `${k}-01`, bucket_end: `${k}-28`, [measures[0]]: 400 })) };
    const { container } = renderWithProviders(<V2WidgetBody def={d} visual={visual} catalog={catalog} result={c} loading={false} error={null} testKey="compare"
      comparison={{ result: p, window: { from: '2026-04-01', to: '2026-05-31' }, previousWindow: { from: '2026-01-01', to: '2026-02-28' }, label: 'previous period' }} />);
    expect(container.querySelector('[stroke-dasharray="5 4"]')).not.toBeNull();
    expect(screen.getByRole('table')).toHaveTextContent('Previous bucket');
    expect(screen.getByRole('table')).toHaveTextContent('2026-01-01 to 2026-01-28');
    expect(screen.getByTestId('widget-comparison-note')).toHaveTextContent('boundary buckets may be partial');
  });

  it('shows a KPI target as status, attainment rail and gap; a missed target is Behind', () => {
    const d: DefinitionV2 = { v: 1, query: { measures: [measures[0]] }, display: { target: { value: 30000, direction: 'at_least', risk_margin: 3000 } } };
    const r = { ...result, columns: [result.columns[1]], rows: [{ [measures[0]]: 24860 }], totals: { [measures[0]]: 24860 } };
    renderWithProviders(<V2WidgetBody def={d} visual="kpi" catalog={catalog} result={r} loading={false} error={null} testKey="target" />);
    const tile = screen.getByTestId('dashboard-widget-value-target');
    expect(tile).toHaveTextContent('83%');
    expect(tile).toHaveTextContent('short');
    expect(tile).toHaveTextContent('Behind');
    expect(screen.getByRole('progressbar', { name: /83% of target/ })).toBeInTheDocument();
  });

  it('draws a monthly target line on an additive trend', () => {
    const d: DefinitionV2 = { v: 1, query: { measures: [measures[0]], breakdowns: ['period'], period: { grain: 'month' } }, display: { target_line: { value: 450 } } };
    const columns: V2Response['columns'] = [
      { id: 'period', kind: 'breakdown', label: 'Period', fields: ['bucket_key', 'bucket_start', 'bucket_end'] },
      { id: measures[0], kind: 'measure', label: 'Support USD', fields: [measures[0]], unit: 'usd' },
    ];
    const r = { ...result, columns, rows: ['2026-07', '2026-08'].map((k) => ({ bucket_key: k, bucket_start: `-01`, bucket_end: `-28`, [measures[0]]: 500 })) };
    const { container } = renderWithProviders(<V2WidgetBody def={d} visual="line" catalog={catalog} result={r} loading={false} error={null} testKey="tline" />);
    expect(container.textContent).toMatch(/Target: .*450.* \/ month/);
  });

  it('a KPI without a target shows no target rail', () => {
    const r = { ...result, columns: [result.columns[1]], rows: [{ [measures[0]]: 5 }], totals: { [measures[0]]: 5 } };
    renderWithProviders(<V2WidgetBody def={{ v: 1, query: { measures: [measures[0]] } }} visual="kpi" catalog={catalog} result={r} loading={false} error={null} testKey="notarget" />);
    expect(screen.queryByTestId('figure-target-progress')).toBeNull();
  });

  it('a KPI label that only repeats the card title is kept for screen readers but not drawn (board D2)', () => {
    const r = { ...result, columns: [result.columns[1]], rows: [{ [measures[0]]: 0 }], totals: { [measures[0]]: 0 } };
    const kpiDef = { v: 1 as const, query: { measures: [measures[0]] } };
    const { unmount } = renderWithProviders(<V2WidgetBody def={kpiDef} visual="kpi" catalog={catalog} result={r} loading={false} error={null} testKey="dup" cardTitle="support usd" />);
    const hidden = screen.getByTestId('dashboard-widget-value-dup-label');
    expect(hidden).toHaveTextContent('Support USD');
    expect(getComputedStyle(hidden).position).toBe('absolute');
    unmount();
    renderWithProviders(<V2WidgetBody def={kpiDef} visual="kpi" catalog={catalog} result={r} loading={false} error={null} testKey="own" cardTitle="Spend this quarter" />);
    expect(getComputedStyle(screen.getByTestId('dashboard-widget-value-own-label')).position).not.toBe('absolute');
  });

  it('adds comparison table columns with the original currency and rate units', () => {
    renderWithProviders(<V2WidgetBody def={{ ...def, display: { compare: true } }} visual="table" catalog={catalog} result={result} loading={false} error={null} testKey="compare-table"
      comparison={{ result, window: null, previousWindow: null, label: 'previous period' }} />);
    expect(screen.getByTestId('grid-boundary')).toHaveTextContent('Support USD, previous period ($)');
    expect(screen.getByTestId('grid-boundary')).toHaveTextContent('Delivery rate, previous period (%)');
  });
  it.each(['dual_axis', 'scatter'] as const)('pauses %s safely when catalog metadata is unavailable', (visual) => {
    renderWithProviders(<V2WidgetBody def={def} visual={visual} catalog={null} result={result} loading={false} error={null} testKey="metadata" />);
    expect(screen.getByTestId('dashboard-widget-model-unavailable-metadata')).toHaveTextContent('data model');
  });
  it('draws two real axes and formats each series with its own unit', () => {
    const { container } = renderWithProviders(<V2WidgetBody def={def} visual="dual_axis" catalog={catalog} result={result} loading={false} error={null} testKey="dual" />);
    expect(container.querySelectorAll('.recharts-yAxis')).toHaveLength(2);
    expect(screen.getByTestId('chart-axis-title-top')).toHaveTextContent('Support USD ($)');
    expect(screen.getByTestId('chart-axis-title-right')).toHaveTextContent('Delivery rate (%)');
    expect(screen.getByRole('table')).toHaveTextContent('25.0%');
    expect(container.querySelectorAll('.recharts-bar-rectangle').length).toBeGreaterThan(0);
    expect(screen.queryByTestId('grid-boundary')).not.toBeInTheDocument();
  });

  it('draws zero and negative scatter points, omits missing coordinates and filters an actual mark', () => {
    const select = vi.fn();
    const { container } = renderWithProviders(<V2WidgetBody def={def} visual="scatter" catalog={catalog} result={result} loading={false} error={null} onSelect={select} testKey="scatter" />);
    const points = container.querySelectorAll('.recharts-scatter-symbol');
    expect(points).toHaveLength(2);
    expect(screen.getByText('1 categories omitted: both measures must be reported.')).toBeInTheDocument();
    fireEvent.click(points[0], { ctrlKey: true });
    expect(select).toHaveBeenCalledWith(expect.objectContaining({ breakdown: 'customer', value: 1, label: 'Kestrel' }), true);
    fireEvent.click(screen.getByRole('button', { name: /Marula:/ }));
    expect(select).toHaveBeenLastCalledWith(expect.objectContaining({ value: 2 }), false);
  });

  it('reshapes a pivot and retains a non-additive server grand total', () => {
    const pivot: DefinitionV2 = { ...def, query: { ...def.query, breakdowns: ['customer', 'status'] } };
    const response = { ...result, totals: { [measures[0]]: 100, [measures[1]]: 0.8 },
      columns: [...result.columns, { id: 'status', kind: 'breakdown' as const, label: 'Status', fields: ['status'] }],
      rows: result.rows.map((r, i) => ({ ...r, status: i === 0 ? 'settled' : 'ended' })) };
    renderWithProviders(<V2WidgetBody def={pivot} visual="pivot" catalog={catalog} result={response} loading={false} error={null} testKey="pivot" />);
    expect(screen.getByTestId('builder-pivot')).toBeInTheDocument();
    expect(screen.getByTestId('grid-boundary')).toHaveTextContent('settled');
    expect(screen.getByTestId('grid-boundary')).toHaveTextContent('Row total: Support USD');
    expect(screen.getByTestId('grid-boundary')).not.toHaveTextContent('Row total: Delivery rate');
    expect(screen.getByTestId('pivot-grand-total')).toHaveTextContent('80.0%');
  });

  it('provides recoverable loading, error, refusal and empty states', () => {
    const retry = vi.fn();
    const clear = vi.fn();
    const props = { def, visual: 'hbar' as const, catalog, testKey: 'state', loading: false, error: null };
    const view = renderWithProviders(<V2WidgetBody {...props} result={undefined} loading />);
    expect(screen.getByRole('status', { name: 'Loading' })).toBeInTheDocument();
    view.rerender(<V2WidgetBody {...props} result={undefined} error={new Error('Failed')} onRetry={retry} />);
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(retry).toHaveBeenCalledOnce();
    view.rerender(<V2WidgetBody {...props} result={{ ...result, ok: false, refusals: [{ measure: null, reason: 'Not allowed at this grain' }] }} />);
    expect(screen.getByTestId('dashboard-widget-refused-state')).toHaveTextContent('Not allowed at this grain');
    view.rerender(<V2WidgetBody {...props} result={{ ...result, rows: [] }} onClearFilters={clear} />);
    fireEvent.click(screen.getByRole('button', { name: 'Clear filters' }));
    expect(clear).toHaveBeenCalledOnce();
  });
});

describe('gridColumns', () => {
  const cols: TableCol[] = [
    { field: 'customer_name', header: 'Customer', kind: 'entity', id: 'customer' },
    { field: 'm', header: 'Sell-out units (units)', kind: 'measure', id: 'dsi_sellout.units', unit: 'units' },
  ];

  it('right-aligns numbers under their header and leaves no lone filter button in the header', () => {
    const [name, measure] = gridColumns(cols, undefined);
    expect(name.suppressHeaderFilterButton).toBe(true);
    expect(measure.suppressHeaderFilterButton).toBe(true);
    expect(measure.cellStyle).toMatchObject({ justifyContent: 'flex-end' });
    expect(name.cellStyle).toBeUndefined();
  });
});

describe('series limit on a chart split by category over time', () => {
  const d: DefinitionV2 = { v: 1, query: { measures: [measures[0]], breakdowns: ['period', 'customer'], period: { grain: 'week' } } };
  const columns: V2Response['columns'] = [
    { id: 'period', kind: 'breakdown', label: 'Period', fields: ['bucket_key', 'bucket_start', 'bucket_end'] },
    { id: 'customer', kind: 'breakdown', label: 'Customer', fields: ['customer_id', 'customer_name'] },
    { id: measures[0], kind: 'measure', label: 'Support USD', fields: [measures[0]], unit: 'usd' },
  ];
  const names = ['Alpha', 'Bravo', 'Charlie', 'Delta', 'Echo', 'Foxtrot', 'Golf'];
  const rows = names.flatMap((n, i) =>
    ['2026-W01', '2026-W02'].map((k) => ({
      bucket_key: k, bucket_start: '2026-01-05', bucket_end: '2026-01-11', customer_id: i + 1, customer_name: n, [measures[0]]: (names.length - i) * 100,
    })),
  );
  const r: V2Response = { ...result, columns, rows };

  it('starts at the top 5, says which series are left out, and shows more on request', () => {
    renderWithProviders(<V2WidgetBody def={d} visual="line" catalog={catalog} result={r} loading={false} error={null} testKey="series" />);
    expect(screen.getByTestId('dashboard-series-omitted-series')).toHaveTextContent('2 more not shown');
    expect(screen.getByRole('button', { name: 'Show top 5' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.queryByRole('combobox', { name: 'Sort' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Show all' }));
    expect(screen.queryByTestId('dashboard-series-omitted-series')).toBeNull();
    expect(screen.getAllByText('Golf').length).toBeGreaterThan(0);
  });
});
