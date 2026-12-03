/**
 * Overview home grid (home restyle 2026-12-03): one 12-column grid holding every widget of the home dashboard plus three
 * built-in tiles (Needs attention, Stock health, Pinned reports). Each person's arrangement is their own UI layout
 * (`user_ui_layout`, key `dashboard.home.grid`), one entry per dashboard. The dashboard's own `layout_json` is the job
 * default's starting arrangement and is never written from here; it only decides the reading order of the default.
 */

import type { GridBox } from '@/features/dashboards/DashboardGrid';
import type { DashboardWidget } from '@/features/dashboards/types';

export const HOME_GRID_KEY = 'dashboard.home.grid';
export const HOME_GRID_URL = `/api/v1/me/ui-layout/${HOME_GRID_KEY}`;

export type BuiltInTile = 'attention' | 'stock' | 'pinned';
export type TileKind = 'attention' | 'kpi' | 'trend' | 'bars' | 'other' | 'table' | 'stock' | 'pinned';
export type HomeTile = { key: string; kind: TileKind; widget?: DashboardWidget };
export type HomeLayout = Record<string, GridBox>;

/** Stored value: `{ v: 1, dashboards: { "<dashboard id>": { "<tile key>": box } } }`. */
export type HomeGridDoc = { v: 1; dashboards: Record<string, HomeLayout> };
export type HomeGridResponse = { key: string; value: Partial<HomeGridDoc> | null; updated_at: string | null };

const COLS = 12;
const MIN_W = 3;
const MIN_H = 4;
/** One grid row is 36 px with an 8 px gap. */
const ROW_PX = 44;

export const MAX_TARGET_TILES = 3;

export const widgetKey = (id: number) => `w:${id}`;

/** The grid key for the id a card hands its grip: a widget's number, or a built-in tile's own key. */
export function tileKeyOf(id: number | string): string {
  return typeof id === 'number' ? widgetKey(id) : id;
}

/** Tidy up order (spec B6). `other` (pies, combos, scatter, pivot) sits with the half-width charts. */
export const KIND_ORDER: TileKind[] = ['attention', 'kpi', 'trend', 'bars', 'other', 'table', 'stock', 'pinned'];

const KIND_WIDTH: Record<TileKind, number> = { attention: 12, kpi: 4, trend: 6, bars: 6, other: 6, table: 12, stock: 8, pinned: 4 };
/** Tiles share a row only with their own group: KPIs in thirds, charts in halves, Stock health beside Pinned reports. */
const KIND_ROW: Record<TileKind, string> = { attention: 'full', kpi: 'third', trend: 'half', bars: 'half', other: 'half', table: 'full', stock: 'stock', pinned: 'stock' };
const KIND_HEIGHT: Record<TileKind, number> = { attention: 6, kpi: 5, trend: 8, bars: 9, other: 8, table: 9, stock: 9, pinned: 9 };

export function widgetKind(w: Pick<DashboardWidget, 'visual'>): TileKind {
  switch (w.visual) {
    case 'kpi':
      return 'kpi';
    case 'line':
    case 'area':
      return 'trend';
    case 'bar':
    case 'hbar':
    case 'stacked_bar':
      return 'bars';
    case 'table':
    case 'pivot':
      return 'table';
    default:
      return 'other';
  }
}

/** A KPI widget with a personal target (Dashboard V2 s.6: `definition_v2.display.target`). */
export function hasTarget(w: DashboardWidget): boolean {
  const t = w.definition_v2?.display?.target;
  return w.visual === 'kpi' && typeof t?.value === 'number' && Number.isFinite(t.value);
}

/** Reading order of the dashboard's own arrangement: row, then column, then the saved order. */
export function readingOrder(widgets: DashboardWidget[]): DashboardWidget[] {
  const pos = (w: DashboardWidget) => ({ y: w.layout_json?.y ?? Number.MAX_SAFE_INTEGER, x: w.layout_json?.x ?? 0 });
  return widgets
    .map((w, i) => ({ w, i }))
    .sort((a, b) => pos(a.w).y - pos(b.w).y || pos(a.w).x - pos(b.w).x || a.w.sort_order - b.w.sort_order || a.i - b.i)
    .map(({ w }) => w);
}

/** The first three target KPIs go to the target row; every other widget, any further target included, goes to the grid. */
export function splitHome(widgets: DashboardWidget[]): { targets: DashboardWidget[]; grid: DashboardWidget[] } {
  const ordered = readingOrder(widgets);
  const targets = ordered.filter(hasTarget).slice(0, MAX_TARGET_TILES);
  const inRow = new Set(targets.map((w) => w.id));
  return { targets, grid: ordered.filter((w) => !inRow.has(w.id)) };
}

/** Needs attention first, then the widgets in reading order, then Stock health and Pinned reports. */
export function homeTiles(gridWidgets: DashboardWidget[]): HomeTile[] {
  return [
    { key: 'attention', kind: 'attention' },
    ...gridWidgets.map((w) => ({ key: widgetKey(w.id), kind: widgetKind(w), widget: w })),
    { key: 'stock', kind: 'stock' },
    { key: 'pinned', kind: 'pinned' },
  ];
}

/** Rows the attention tile needs for `count` items laid out three across (header, item rows, footer). */
export function attentionRows(count: number): number {
  if (count <= 0) return MIN_H;
  const px = 50 + 34 + Math.ceil(count / 3) * 132;
  return Math.max(MIN_H, Math.min(16, Math.ceil((px + 8) / ROW_PX)));
}

/** Default height of a tile in grid rows: a widget keeps the height its dashboard gave it. */
export function tileHeight(t: HomeTile, attentionCount: number): number {
  if (t.kind === 'attention') return attentionRows(attentionCount);
  const h = t.widget?.layout_json?.h;
  return typeof h === 'number' && h >= MIN_H ? Math.round(h) : KIND_HEIGHT[t.kind];
}

/**
 * Lay tiles out left to right at their kind's width (attention and tables full, line/area and bars half, KPIs a third,
 * Stock health two thirds, Pinned reports one third), each row holding one group only (`KIND_ROW`). A row that would not
 * be full is widened so no half row is left empty, and every tile in a row takes the row's height (a shorter chart is
 * centred in its box by the card).
 */
export function packTiles(tiles: HomeTile[], heightOf: (t: HomeTile) => number, startY = 0): HomeLayout {
  const out: HomeLayout = {};
  let y = startY;
  let row: { t: HomeTile; w: number }[] = [];
  const close = () => {
    if (!row.length) return;
    const used = row.reduce((n, r) => n + r.w, 0);
    if (used < COLS) {
      const spare = COLS - used;
      const each = Math.floor(spare / row.length);
      row = row.map((r, i) => ({ ...r, w: r.w + each + (i === row.length - 1 ? spare - each * row.length : 0) }));
    }
    const h = Math.max(...row.map((r) => heightOf(r.t)));
    let x = 0;
    for (const r of row) {
      out[r.t.key] = { x, y, w: r.w, h };
      x += r.w;
    }
    y += h;
    row = [];
  };
  let x = 0;
  for (const t of tiles) {
    const w = KIND_WIDTH[t.kind];
    if (x + w > COLS || (row.length && KIND_ROW[row[0].t.kind] !== KIND_ROW[t.kind])) {
      close();
      x = 0;
    }
    row.push({ t, w });
    x += w;
  }
  close();
  return out;
}

export function defaultLayout(tiles: HomeTile[], attentionCount: number): HomeLayout {
  return packTiles(tiles, (t) => tileHeight(t, attentionCount));
}

/** Tidy up (spec B6): a stable sort by kind, then the default packing. */
export function tidyLayout(tiles: HomeTile[], attentionCount: number): HomeLayout {
  const rank = (t: HomeTile) => KIND_ORDER.indexOf(t.kind);
  const sorted = tiles.map((t, i) => ({ t, i })).sort((a, b) => rank(a.t) - rank(b.t) || a.i - b.i).map(({ t }) => t);
  return packTiles(sorted, (t) => tileHeight(t, attentionCount));
}

function cleanBox(b: unknown): GridBox | null {
  if (!b || typeof b !== 'object') return null;
  const r = b as Record<string, unknown>;
  const n = (v: unknown) => (typeof v === 'number' && Number.isFinite(v) ? Math.round(v) : null);
  const [x, y, w, h] = [n(r.x), n(r.y), n(r.w), n(r.h)];
  if (x == null || y == null || w == null || h == null) return null;
  const width = Math.max(MIN_W, Math.min(COLS, w));
  return { x: Math.max(0, Math.min(COLS - width, x)), y: Math.max(0, y), w: width, h: Math.max(MIN_H, h) };
}

/** The person's saved arrangement for one dashboard, or null when there is none (or it is not readable). */
export function savedFor(doc: Partial<HomeGridDoc> | null | undefined, dashboardId: number | undefined): HomeLayout | null {
  if (dashboardId == null || !doc || typeof doc !== 'object') return null;
  const entry = doc.dashboards?.[String(dashboardId)];
  if (!entry || typeof entry !== 'object') return null;
  const out: HomeLayout = {};
  for (const [k, v] of Object.entries(entry)) {
    const box = cleanBox(v);
    if (box) out[k] = box;
  }
  return Object.keys(out).length ? out : null;
}

/**
 * What the grid shows: the saved boxes of tiles that still exist, and tiles the saved layout does not know (a widget
 * added since) packed below them. Without a saved layout, the default.
 */
export function effectiveLayout(tiles: HomeTile[], saved: HomeLayout | null, attentionCount: number): HomeLayout {
  if (!saved) return defaultLayout(tiles, attentionCount);
  const out: HomeLayout = {};
  const missing: HomeTile[] = [];
  for (const t of tiles) {
    if (saved[t.key]) out[t.key] = saved[t.key];
    else missing.push(t);
  }
  const bottom = Object.values(out).reduce((m, b) => Math.max(m, b.y + b.h), 0);
  return { ...out, ...packTiles(missing, (t) => tileHeight(t, attentionCount), bottom) };
}

/** The stored document with this dashboard's arrangement set (`layout`) or removed (`null`); other dashboards are kept. */
export function withDashboard(doc: Partial<HomeGridDoc> | null | undefined, dashboardId: number, layout: HomeLayout | null): HomeGridDoc {
  const dashboards: Record<string, HomeLayout> = { ...(doc && typeof doc === 'object' && doc.dashboards && typeof doc.dashboards === 'object' ? doc.dashboards : {}) };
  if (layout) dashboards[String(dashboardId)] = layout;
  else delete dashboards[String(dashboardId)];
  return { v: 1, dashboards };
}

/** Tiles in the order a single column shows them (the phone): row, then column. */
export function stackOrder(tiles: HomeTile[], layout: HomeLayout): HomeTile[] {
  const at = (t: HomeTile) => layout[t.key] ?? { x: 0, y: Number.MAX_SAFE_INTEGER, w: 0, h: 0 };
  return tiles
    .map((t, i) => ({ t, i }))
    .sort((a, b) => at(a.t).y - at(b.t).y || at(a.t).x - at(b.t).x || a.i - b.i)
    .map(({ t }) => t);
}
