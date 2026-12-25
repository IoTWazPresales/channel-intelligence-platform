import { describe, expect, it } from 'vitest';

import type { DashboardWidget, WidgetVisual } from '@/features/dashboards/types';

import {
  defaultLayout,
  effectiveLayout,
  fitLayout,
  hasTarget,
  isFitTile,
  homeTiles,
  readingOrder,
  rowsForPx,
  savedFor,
  settleLayout,
  splitHome,
  stackOrder,
  tidyLayout,
  tileKeyOf,
  widgetKind,
  withDashboard,
} from './homeLayout';

let nextId = 1;
/** A breakdown each visual suits, so a v1 fixture widget draws the visual it was saved with. */
const GRAINS: Partial<Record<WidgetVisual, string[]>> = { line: ['period'], area: ['period'], bar: ['period'], hbar: ['customer'], pie: ['customer'], table: ['customer', 'product'] };
function widget(visual: WidgetVisual, extra: Partial<DashboardWidget> = {}): DashboardWidget {
  const id = nextId++;
  return {
    id,
    dashboard_id: 1,
    title: `W${id}`,
    visual,
    metric_key: 'm',
    grains: GRAINS[visual] ?? [],
    filters: {},
    period_grain: null,
    layout_json: null,
    saved_report_id: null,
    sort_order: id,
    ...extra,
  };
}
const target = (extra: Partial<DashboardWidget> = {}) =>
  widget('kpi', { definition_v2: { v: 1, query: { measures: ['m'] }, display: { target: { value: 100, direction: 'at_least' } } }, ...extra });

describe('home tiles', () => {
  it('a KPI with a personal target is a target; a KPI without one, or a chart, is not', () => {
    expect(hasTarget(target())).toBe(true);
    expect(hasTarget(widget('kpi'))).toBe(false);
    expect(hasTarget(widget('line', { definition_v2: target().definition_v2 }))).toBe(false);
  });

  it('puts the first three targets in the target row and every other widget in the grid, nothing hidden', () => {
    const ws = [target(), target(), widget('line'), target(), target(), widget('kpi')];
    const { targets, grid } = splitHome(ws);
    expect(targets.map((w) => w.id)).toEqual([ws[0].id, ws[1].id, ws[3].id]);
    expect(grid.map((w) => w.id)).toEqual([ws[2].id, ws[4].id, ws[5].id]);
    expect(targets.length + grid.length).toBe(ws.length);
  });

  it('follows the dashboard arrangement (row, then column) before the saved order', () => {
    const a = widget('line', { layout_json: { x: 6, y: 0, w: 6, h: 8 } });
    const b = widget('line', { layout_json: { x: 0, y: 0, w: 6, h: 8 } });
    const c = widget('bar', { layout_json: { x: 0, y: 8, w: 6, h: 8 } });
    expect(readingOrder([c, a, b]).map((w) => w.id)).toEqual([b.id, a.id, c.id]);
  });

  it('the built-in tiles frame the widgets: attention first, stock and pinned last', () => {
    const keys = homeTiles([widget('line')]).map((t) => t.key);
    expect(keys[0]).toBe('attention');
    expect(keys.slice(-2)).toEqual(['stock', 'pinned']);
    expect(tileKeyOf(12)).toBe('w:12');
    expect(tileKeyOf('stock')).toBe('stock');
  });
});

describe('default arrangement (spec B5)', () => {
  it('attention full width, a line/area pair and a bar/ranking pair at half width, tables full, stock 2/3 beside pinned 1/3', () => {
    const line = widget('line');
    const area = widget('area');
    const bar = widget('bar');
    const hbar = widget('hbar');
    const table = widget('table');
    const tiles = homeTiles([line, area, bar, hbar, table]);
    const l = defaultLayout(tiles, {});
    expect(l.attention).toMatchObject({ x: 0, y: 0, w: 12 });
    expect(l[`w:${line.id}`]).toMatchObject({ x: 0, w: 6 });
    expect(l[`w:${area.id}`]).toMatchObject({ x: 6, w: 6, y: l[`w:${line.id}`].y });
    expect(l[`w:${bar.id}`]).toMatchObject({ x: 0, w: 6 });
    expect(l[`w:${hbar.id}`]).toMatchObject({ x: 6, w: 6, y: l[`w:${bar.id}`].y });
    expect(l[`w:${table.id}`]).toMatchObject({ x: 0, w: 12 });
    expect(l.stock).toMatchObject({ x: 0, w: 8 });
    expect(l.pinned).toMatchObject({ x: 8, w: 4, y: l.stock.y });
  });

  it('gives every chart in a row the row height, so a shorter chart is centred rather than leaving a gap', () => {
    const tall = widget('line', { layout_json: { h: 11 } });
    const short = widget('line', { layout_json: { h: 6 } });
    const l = defaultLayout(homeTiles([tall, short]), {});
    expect(l[`w:${tall.id}`].h).toBe(11);
    expect(l[`w:${short.id}`].h).toBe(11);
  });

  it('widens a half-width chart left alone in its row instead of leaving half a row empty', () => {
    const line = widget('line');
    const table = widget('table');
    const l = defaultLayout(homeTiles([line, table]), {});
    expect(l[`w:${line.id}`]).toMatchObject({ x: 0, w: 12 });
  });

  it('never overlaps two tiles', () => {
    const tiles = homeTiles([widget('kpi'), widget('line'), widget('hbar'), widget('area'), widget('table'), widget('pie')]);
    const l = defaultLayout(tiles, { attention: 7, stock: 12 });
    const boxes = Object.values(l);
    for (let i = 0; i < boxes.length; i += 1) {
      for (let j = i + 1; j < boxes.length; j += 1) {
        const a = boxes[i];
        const b = boxes[j];
        expect(a.x < b.x + b.w && a.x + a.w > b.x && a.y < b.y + b.h && a.y + a.h > b.y).toBe(false);
      }
      expect(boxes[i].x + boxes[i].w).toBeLessThanOrEqual(12);
    }
  });

  it('keeps a KPI without a target a third wide even alone in its row, at its content height', () => {
    const kpi = widget('kpi', { layout_json: { x: 0, y: 0, w: 12, h: 8 } });
    const l = defaultLayout(homeTiles([kpi]), { [`w:${kpi.id}`]: 3 });
    expect(l[`w:${kpi.id}`]).toMatchObject({ x: 0, w: 4, h: 3 });
  });

  it('gives content tiles the rows their measured content needs, and charts their fixed height', () => {
    const line = widget('line', { layout_json: { h: 8 } });
    const tiles = homeTiles([line]);
    const l = defaultLayout(tiles, { attention: 5, stock: 7, pinned: 2 });
    expect(l.attention.h).toBe(5);
    expect(l[`w:${line.id}`].h).toBe(8);
    expect(l.stock).toMatchObject({ h: 7 });
    expect(l.pinned).toMatchObject({ h: 2, y: l.stock.y });
  });

  it('turns measured pixels into grid rows, never under two rows, capped per kind', () => {
    expect(rowsForPx(0, 'kpi')).toBe(2);
    expect(rowsForPx(80, 'kpi')).toBe(2);
    expect(rowsForPx(81, 'kpi')).toBe(3);
    expect(rowsForPx(124, 'pinned')).toBe(3);
    expect(rowsForPx(5000, 'stock')).toBe(14);
    expect(rowsForPx(5000, 'attention')).toBe(20);
  });

  it('places a v1 widget by what it draws: a saved line over customer x product draws ranked bars, a saved table stays a table', () => {
    expect(widgetKind(widget('line', { grains: ['customer', 'product'] }))).toBe('ranked');
    expect(widgetKind(widget('table', { grains: ['distributor', 'product'] }))).toBe('table');
    expect(widgetKind(widget('kpi', { grains: ['period'] }))).toBe('kpi');
  });
});

describe('ranked bars (board D9)', () => {
  it('are content-sized: the tile grows to the Top-N rows instead of scrolling inside the chart', () => {
    const hbar = widget('hbar');
    expect(widgetKind(hbar)).toBe('ranked');
    expect(isFitTile({ kind: 'ranked' })).toBe(true);
    expect(isFitTile({ kind: 'bars' })).toBe(false);
    // 15 rows of two-line names: about 700 px of chart and controls fits well inside the cap.
    expect(rowsForPx(760, 'ranked')).toBe(18);
  });

  it('a tall ranking beside a bar chart does not stretch the chart to its height', () => {
    const bar = widget('bar');
    const hbar = widget('hbar');
    const l = defaultLayout(homeTiles([bar, hbar]), { [`w:${hbar.id}`]: 18 });
    expect(l[`w:${hbar.id}`]).toMatchObject({ w: 6, h: 18 });
    expect(l[`w:${bar.id}`]).toMatchObject({ w: 6, h: 9, y: l[`w:${hbar.id}`].y });
  });
});

describe('rows', () => {
  it.each([
    [1, [4]],
    [2, [6, 6]],
    [3, [4, 4, 4]],
    [4, [3, 3, 3, 3]],
    [5, [4, 4, 4, 6, 6]],
    [6, [4, 4, 4, 4, 4, 4]],
    [7, [3, 3, 3, 3, 4, 4, 4]],
    [9, [4, 4, 4, 4, 4, 4, 4, 4, 4]],
  ])('%i KPIs take widths %j', (n, widths) => {
    const kpis = Array.from({ length: n }, () => widget('kpi'));
    const l = defaultLayout(homeTiles(kpis), {});
    expect(kpis.map((k) => l[`w:${k.id}`].w)).toEqual(widths);
  });

  it('line/area, bars and other charts never share a row with each other; one alone fills the width', () => {
    const [line, bar, pie] = [widget('line'), widget('bar'), widget('pie')];
    const l = defaultLayout(homeTiles([pie, bar, line]), {});
    const boxes = [line, bar, pie].map((w) => l[`w:${w.id}`]);
    for (const b of boxes) expect(b).toMatchObject({ x: 0, w: 12 });
    expect(boxes[0].y).toBeLessThan(boxes[1].y);
    expect(boxes[1].y).toBeLessThan(boxes[2].y);
  });
});

/** The widgets of each starter in apps/api/app/services/dashboard_templates.py: visual, then layout x, y, w, h. */
const STARTERS: Record<string, Array<[WidgetVisual, number, number, number, number]>> = {
  account_overview: [
    ['kpi', 0, 0, 4, 5], ['kpi', 4, 0, 4, 5], ['kpi', 8, 0, 4, 5], ['line', 0, 5, 8, 8], ['hbar', 8, 5, 4, 8],
    ['hbar', 0, 13, 12, 8], ['kpi', 0, 21, 6, 5], ['kpi', 6, 21, 6, 5], ['table', 0, 26, 12, 10],
  ],
  sellthrough_stock: [
    ['kpi', 0, 0, 6, 5], ['kpi', 6, 0, 6, 5], ['hbar', 0, 5, 6, 8], ['line', 6, 5, 6, 8], ['kpi', 0, 13, 6, 5],
    ['kpi', 6, 13, 6, 5], ['table', 0, 18, 12, 8],
  ],
  cpor_cases: [
    ['kpi', 0, 0, 3, 5], ['kpi', 3, 0, 3, 5], ['kpi', 6, 0, 3, 5], ['kpi', 9, 0, 3, 5], ['hbar', 0, 5, 4, 8],
    ['table', 4, 5, 8, 8], ['bar', 0, 13, 6, 8], ['hbar', 6, 13, 6, 8],
  ],
  my_accounts: [
    ['kpi', 0, 0, 6, 5], ['kpi', 6, 0, 6, 5], ['hbar', 0, 5, 12, 8], ['line', 0, 13, 12, 8], ['kpi', 0, 21, 6, 5],
    ['kpi', 6, 21, 6, 5], ['hbar', 0, 26, 12, 8], ['table', 0, 34, 12, 8],
  ],
};

describe.each(Object.keys(STARTERS))('starter %s', (name) => {
  const widgets = STARTERS[name].map(([visual, x, y, w, h]) =>
    widget(visual, { layout_json: { x, y, w, h }, definition_v2: { v: 1, query: { measures: ['m'] } } }),
  );
  const tiles = homeTiles(splitHome(widgets).grid);
  // The starter's rankings measure 13 and 10 rows, in turn.
  const ranked = tiles.filter((t) => t.kind === 'ranked').map((t, i): [string, number] => [t.key, i % 2 ? 10 : 13]);
  const fit: Record<string, number> = { attention: 5, stock: 7, pinned: 2, ...Object.fromEntries(ranked) };
  const l = effectiveLayout(tiles, null, fit);

  it('opens in the Tidy up arrangement when nothing is saved, rankings at their content height', () => {
    expect(l).toEqual(tidyLayout(tiles, fit));
    expect(Object.keys(l).sort()).toEqual(tiles.map((t) => t.key).sort());
    for (const [key, rows] of ranked) expect(l[key].h).toBe(rows);
  });

  it('has no overlap and nothing outside the grid', () => {
    const boxes = Object.values(l);
    boxes.forEach((a, i) => {
      expect(a.x + a.w).toBeLessThanOrEqual(12);
      for (const b of boxes.slice(i + 1)) {
        expect(a.x < b.x + b.w && a.x + a.w > b.x && a.y < b.y + b.h && a.y + a.h > b.y).toBe(false);
      }
    });
  });

  it('fills every row unless it holds one KPI, and puts no line chart beside a ranking', () => {
    const rows = new Map<number, typeof tiles>();
    for (const t of tiles) rows.set(l[t.key].y, [...(rows.get(l[t.key].y) ?? []), t]);
    for (const row of rows.values()) {
      const kinds = row.map((t) => t.kind);
      const singleKpi = row.length === 1 && kinds[0] === 'kpi';
      if (!singleKpi) expect(row.reduce((n, t) => n + l[t.key].w, 0)).toBe(12);
      if (kinds.includes('kpi')) expect(new Set(row.map((t) => l[t.key].h)).size).toBe(1);
      if (kinds.includes('trend')) expect(kinds.every((k) => k === 'trend')).toBe(true);
    }
  });

  it('leaves a saved layout exactly as saved', () => {
    const saved = Object.fromEntries([...tiles].reverse().map((t, i) => [t.key, { x: 0, y: i * 6, w: 7, h: 6, sized: true as const }]));
    expect(effectiveLayout(tiles, saved, fit)).toEqual(saved);
  });
});

describe('content heights in a saved layout', () => {
  it('applies the measured height to a tile the person did not size, and keeps a height they set', () => {
    const kpi = widget('kpi');
    const tiles = homeTiles([kpi]);
    const saved = {
      attention: { x: 0, y: 0, w: 12, h: 10 },
      [`w:${kpi.id}`]: { x: 0, y: 10, w: 4, h: 8 },
      stock: { x: 0, y: 18, w: 8, h: 9 },
      pinned: { x: 8, y: 18, w: 4, h: 9, sized: true as const },
    };
    const l = fitLayout(saved, tiles, { attention: 4, [`w:${kpi.id}`]: 3, stock: 6, pinned: 2 });
    expect(l.attention).toMatchObject({ y: 0, h: 4 });
    expect(l[`w:${kpi.id}`]).toMatchObject({ y: 4, h: 3 });
    expect(l.stock).toMatchObject({ y: 7, h: 6 });
    expect(l.pinned).toMatchObject({ y: 7, h: 9, sized: true });
  });

  it('pushes a tile below one that grew into it, and closes bands no tile covers, without floating tiles sideways', () => {
    const l = settleLayout({
      a: { x: 0, y: 0, w: 12, h: 6 },
      b: { x: 0, y: 4, w: 6, h: 4 },
      c: { x: 6, y: 12, w: 6, h: 4 },
    });
    expect(l.a).toMatchObject({ y: 0 });
    expect(l.b).toMatchObject({ x: 0, y: 6 });
    expect(l.c).toMatchObject({ x: 6, y: 10 });
  });
});

describe('Tidy up (spec B6)', () => {
  it('stable-sorts by kind: attention, KPI, line/area, bar/hbar, table, stock, pinned; line and bar at half width', () => {
    const table = widget('table');
    const bar1 = widget('bar');
    const line = widget('line');
    const kpi = widget('kpi');
    const bar2 = widget('hbar');
    const area = widget('area');
    const tiles = homeTiles([table, bar1, line, kpi, bar2, area]);
    const l = tidyLayout(tiles, {});
    const order = stackOrder(tiles, l).map((t) => t.key);
    expect(order).toEqual(['attention', `w:${kpi.id}`, `w:${line.id}`, `w:${area.id}`, `w:${bar1.id}`, `w:${bar2.id}`, `w:${table.id}`, 'stock', 'pinned']);
    expect(l[`w:${line.id}`].w).toBe(6);
    expect(l[`w:${bar1.id}`].w).toBe(6);
    expect(l[`w:${table.id}`].w).toBe(12);
  });
});

describe('saved layout', () => {
  it('reads only well-formed boxes of the asked dashboard and keeps them inside the grid', () => {
    const doc = { v: 1 as const, dashboards: { '4': { attention: { x: 20, y: 0, w: 40, h: 1 }, broken: { x: 'a' } }, '5': { stock: { x: 0, y: 0, w: 6, h: 6 } } } };
    expect(savedFor(doc as never, 4)).toEqual({ attention: { x: 0, y: 0, w: 12, h: 2 } });
    expect(savedFor(doc as never, 9)).toBeNull();
    expect(savedFor(null, 4)).toBeNull();
  });

  it('uses the saved boxes and packs a widget added since below them', () => {
    const line = widget('line');
    const added = widget('bar');
    const tiles = homeTiles([line, added]);
    const saved = { attention: { x: 0, y: 0, w: 12, h: 5 }, [`w:${line.id}`]: { x: 0, y: 5, w: 12, h: 8 }, stock: { x: 0, y: 13, w: 6, h: 9 }, pinned: { x: 6, y: 13, w: 6, h: 9 } };
    const l = effectiveLayout(tiles, saved, { attention: 5, stock: 9, pinned: 9 });
    expect(l[`w:${line.id}`]).toEqual(saved[`w:${line.id}`]);
    expect(l.stock).toEqual(saved.stock);
    expect(l[`w:${added.id}`].y).toBe(22);
  });

  it('sets or removes one dashboard and keeps the others', () => {
    const doc = { v: 1 as const, dashboards: { '5': { stock: { x: 0, y: 0, w: 6, h: 6 } } } };
    const set = withDashboard(doc, 4, { attention: { x: 0, y: 0, w: 12, h: 5 } });
    expect(Object.keys(set.dashboards).sort()).toEqual(['4', '5']);
    const cleared = withDashboard(set, 4, null);
    expect(cleared).toEqual({ v: 1, dashboards: { '5': { stock: { x: 0, y: 0, w: 6, h: 6 } } } });
    expect(withDashboard(null, 4, null)).toEqual({ v: 1, dashboards: {} });
  });
});
