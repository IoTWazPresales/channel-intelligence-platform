import { describe, expect, it } from 'vitest';

import type { DashboardWidget, WidgetVisual } from '@/features/dashboards/types';

import {
  attentionRows,
  defaultLayout,
  effectiveLayout,
  hasTarget,
  homeTiles,
  readingOrder,
  savedFor,
  splitHome,
  stackOrder,
  tidyLayout,
  tileKeyOf,
  withDashboard,
} from './homeLayout';

let nextId = 1;
function widget(visual: WidgetVisual, extra: Partial<DashboardWidget> = {}): DashboardWidget {
  const id = nextId++;
  return {
    id,
    dashboard_id: 1,
    title: `W${id}`,
    visual,
    metric_key: 'm',
    grains: [],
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
  it('attention full width, line/area and bars in half-width pairs, tables full, stock 2/3 beside pinned 1/3', () => {
    const line = widget('line');
    const area = widget('area');
    const bar = widget('bar');
    const hbar = widget('hbar');
    const table = widget('table');
    const tiles = homeTiles([line, area, bar, hbar, table]);
    const l = defaultLayout(tiles, 3);
    expect(l.attention).toMatchObject({ x: 0, y: 0, w: 12 });
    expect(l[`w:${line.id}`]).toMatchObject({ x: 0, w: 6 });
    expect(l[`w:${area.id}`]).toMatchObject({ x: 6, w: 6, y: l[`w:${line.id}`].y });
    expect(l[`w:${bar.id}`]).toMatchObject({ x: 0, w: 6 });
    expect(l[`w:${hbar.id}`]).toMatchObject({ x: 6, w: 6, y: l[`w:${bar.id}`].y });
    expect(l[`w:${table.id}`]).toMatchObject({ x: 0, w: 12 });
    expect(l.stock).toMatchObject({ x: 0, w: 8 });
    expect(l.pinned).toMatchObject({ x: 8, w: 4, y: l.stock.y });
  });

  it('gives every tile in a row the row height, so a shorter chart is centred rather than leaving a gap', () => {
    const tall = widget('line', { layout_json: { h: 11 } });
    const short = widget('line', { layout_json: { h: 6 } });
    const l = defaultLayout(homeTiles([tall, short]), 0);
    expect(l[`w:${tall.id}`].h).toBe(11);
    expect(l[`w:${short.id}`].h).toBe(11);
  });

  it('widens a half-width chart left alone in its row instead of leaving half a row empty', () => {
    const line = widget('line');
    const table = widget('table');
    const l = defaultLayout(homeTiles([line, table]), 0);
    expect(l[`w:${line.id}`]).toMatchObject({ x: 0, w: 12 });
  });

  it('never overlaps two tiles', () => {
    const tiles = homeTiles([widget('kpi'), widget('line'), widget('hbar'), widget('area'), widget('table'), widget('pie')]);
    const l = defaultLayout(tiles, 7);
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

  it('sizes the attention tile from its item count', () => {
    expect(attentionRows(0)).toBe(4);
    expect(attentionRows(6)).toBeGreaterThan(attentionRows(3));
    expect(attentionRows(500)).toBe(16);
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
    const l = tidyLayout(tiles, 0);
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
    expect(savedFor(doc as never, 4)).toEqual({ attention: { x: 0, y: 0, w: 12, h: 4 } });
    expect(savedFor(doc as never, 9)).toBeNull();
    expect(savedFor(null, 4)).toBeNull();
  });

  it('uses the saved boxes and packs a widget added since below them', () => {
    const line = widget('line');
    const added = widget('bar');
    const tiles = homeTiles([line, added]);
    const saved = { attention: { x: 0, y: 0, w: 12, h: 5 }, [`w:${line.id}`]: { x: 0, y: 5, w: 12, h: 8 }, stock: { x: 0, y: 13, w: 6, h: 9 }, pinned: { x: 6, y: 13, w: 6, h: 9 } };
    const l = effectiveLayout(tiles, saved, 2);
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
