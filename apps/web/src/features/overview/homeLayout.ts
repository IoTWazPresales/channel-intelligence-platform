/**
 * Overview home grid (home restyle 2026-12-03): one 12-column grid holding every widget of the home dashboard plus three
 * built-in tiles (Needs attention, Stock health, Pinned reports). Each person's arrangement is their own UI layout
 * (`user_ui_layout`, key `dashboard.home.grid`), one entry per dashboard. The dashboard's own `layout_json` is the job
 * default's starting arrangement and is never written from here. Without a saved arrangement the grid shows the Tidy up
 * order; the dashboard's own arrangement only decides the order of tiles of the same kind.
 *
 * Heights: content tiles (Needs attention, KPIs, tables, Stock health, Pinned reports) take the rows their measured
 * content needs (`FitRows`, from `rowsForPx`), recomputed when the data changes. Charts fill a fixed box. A height the
 * person set in edit mode (`sized`) wins over the measured one.
 */

import type { GridBox } from '@/features/dashboards/DashboardGrid';
import type { DashboardWidget } from '@/features/dashboards/types';
import { effectiveVisual } from '@/features/dashboards/widgetModel';

export const HOME_GRID_KEY = 'dashboard.home.grid';
export const HOME_GRID_URL = `/api/v1/me/ui-layout/${HOME_GRID_KEY}`;

export type BuiltInTile = 'attention' | 'stock' | 'pinned';
export type TileKind = 'attention' | 'kpi' | 'trend' | 'bars' | 'ranked' | 'other' | 'table' | 'stock' | 'pinned';
export type HomeTile = { key: string; kind: TileKind; widget?: DashboardWidget };
/** A tile's box. `sized`: the person set this height in edit mode, so it wins over the height measured from content. */
export type HomeBox = GridBox & { sized?: true };
export type HomeLayout = Record<string, HomeBox>;
/** Grid rows each content-sized tile needs, from its measured content (see `rowsForPx`). */
export type FitRows = Record<string, number>;

/** Stored value: `{ v: 1, dashboards: { "<dashboard id>": { "<tile key>": box } } }`. */
export type HomeGridDoc = { v: 1; dashboards: Record<string, HomeLayout> };
export type HomeGridResponse = { key: string; value: Partial<HomeGridDoc> | null; updated_at: string | null };

const COLS = 12;
const MIN_W = 3;
/** The home grid's smallest tile: two rows (80 px), so a short tile (a KPI) is not padded out to four. */
export const HOME_MIN_H = 2;
/** One grid row is 36 px with an 8 px gap. */
export const HOME_ROW_PX = 36;
export const HOME_GAP_PX = 8;

export const MAX_TARGET_TILES = 3;

export const widgetKey = (id: number) => `w:${id}`;

/** The grid key for the id a card hands its grip: a widget's number, or a built-in tile's own key. */
export function tileKeyOf(id: number | string): string {
  return typeof id === 'number' ? widgetKey(id) : id;
}

/** Tidy up order (spec B6), also the default. `other` is every chart that is not line/area, bars or a ranking. */
export const KIND_ORDER: TileKind[] = ['attention', 'kpi', 'trend', 'bars', 'ranked', 'other', 'table', 'stock', 'pinned'];

/** Width of a tile in columns. A KPI's is its width when it is alone in its row (see `rowsOf`). */
const KIND_WIDTH: Record<TileKind, number> = { attention: 12, kpi: 4, trend: 6, bars: 6, ranked: 6, other: 6, table: 12, stock: 8, pinned: 4 };
/**
 * Tiles share a row only with their own group: KPIs together, line/area together, bars with rankings, other charts
 * together, Stock health beside Pinned reports. A fixed-height line chart never sits beside a ranking that grows.
 */
const KIND_ROW: Record<TileKind, string> = { attention: 'full', kpi: 'kpi', trend: 'trend', bars: 'bars', ranked: 'bars', other: 'other', table: 'full', stock: 'stock', pinned: 'stock' };
const MAX_KPIS_IN_ROW = 4;
/** Charts fill a fixed box: this is their height when the dashboard gives none. Content tiles start here until measured. */
const KIND_HEIGHT: Record<TileKind, number> = { attention: 6, kpi: 3, trend: 8, bars: 9, ranked: 9, other: 8, table: 9, stock: 9, pinned: 3 };
/**
 * Content-sized tiles: their height follows what they hold. Charts are not: a chart fills the box it is given. Ranked bars
 * are content: the tile grows to show the rows its Top N asks for, with no scrollbar inside the chart (board D9).
 */
const FIT_KINDS: ReadonlySet<TileKind> = new Set<TileKind>(['attention', 'kpi', 'ranked', 'table', 'stock', 'pinned']);
/** The tallest a content-sized tile grows; beyond it the tile scrolls inside its own border. */
const MAX_FIT_ROWS: Record<TileKind, number> = { attention: 20, kpi: 8, trend: 8, bars: 9, ranked: 30, other: 8, table: 14, stock: 14, pinned: 12 };

export function isFitTile(t: Pick<HomeTile, 'kind'>): boolean {
  return FIT_KINDS.has(t.kind);
}

/** Grid rows that show `px` of content: n rows are `36n + 8(n - 1)` px. Never under HOME_MIN_H, never over the kind's cap. */
export function rowsForPx(px: number, kind: TileKind): number {
  const rows = Math.ceil((Math.max(0, px) + HOME_GAP_PX) / (HOME_ROW_PX + HOME_GAP_PX));
  return Math.max(HOME_MIN_H, Math.min(MAX_FIT_ROWS[kind], rows));
}

/** What a widget draws: a v1 widget whose saved visual does not suit its breakdown draws the one that does. */
function drawnVisual(w: Pick<DashboardWidget, 'visual' | 'grains' | 'definition_v2'>) {
  return w.definition_v2 ? w.visual : effectiveVisual(w.visual, w.grains ?? []);
}

export function widgetKind(w: Pick<DashboardWidget, 'visual' | 'grains' | 'definition_v2'>): TileKind {
  switch (drawnVisual(w)) {
    case 'kpi':
      return 'kpi';
    case 'line':
    case 'area':
      return 'trend';
    case 'hbar':
      return 'ranked';
    case 'bar':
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

/**
 * A tile's height in grid rows. A content tile takes the rows its measured content needs (`fit`), or a first guess until
 * it has been measured. A chart keeps the height its dashboard gave it.
 */
export function tileHeight(t: HomeTile, fit: FitRows): number {
  if (isFitTile(t)) return fit[t.key] ?? KIND_HEIGHT[t.kind];
  const h = t.widget?.layout_json?.h;
  return typeof h === 'number' && h >= HOME_MIN_H ? Math.round(h) : KIND_HEIGHT[t.kind];
}

type PackedRow = { t: HomeTile; w: number }[];

/** Row sizes for `n` KPIs: as few rows as fit, as even as possible, the fuller rows first (5 = 3 + 2). */
function kpiRowSizes(n: number): number[] {
  const rows = Math.ceil(n / MAX_KPIS_IN_ROW);
  return Array.from({ length: rows }, (_, i) => Math.floor(n / rows) + (i < n % rows ? 1 : 0));
}

/** Tiles, in order, split into rows that each hold one group and fill the width (a single KPI does not). */
function rowsOf(tiles: HomeTile[]): PackedRow[] {
  const runs: HomeTile[][] = [];
  for (const t of tiles) {
    const run = runs[runs.length - 1];
    if (run && KIND_ROW[run[0].kind] === KIND_ROW[t.kind]) run.push(t);
    else runs.push([t]);
  }
  return runs.flatMap((run) => {
    if (run[0].kind === 'kpi') {
      let from = 0;
      return kpiRowSizes(run.length).map((size) => {
        const w = size === 1 ? KIND_WIDTH.kpi : COLS / size;
        const row = run.slice(from, from + size).map((t) => ({ t, w }));
        from += size;
        return row;
      });
    }
    const rows: PackedRow[] = [];
    let used = COLS;
    for (const t of run) {
      const w = KIND_WIDTH[t.kind];
      if (used + w > COLS) {
        rows.push([]);
        used = 0;
      }
      rows[rows.length - 1].push({ t, w });
      used += w;
    }
    for (const row of rows) if (row.length === 1) row[0].w = COLS;
    return rows;
  });
}

/**
 * Lay tiles out left to right, each row holding one group only (`KIND_ROW`): attention and tables full width, charts in
 * halves, Stock health two thirds beside Pinned reports one third.
 * - Consecutive KPIs form even rows of up to four that fill the width and share the row's height; a single KPI stays a
 *   third wide.
 * - Charts in a row share the row's height (the shorter chart is centred by its card); a tile alone in its row is
 *   widened to the full row. A ranking keeps its own height and does not stretch the bar chart beside it.
 * - Every other tile keeps its own height; the next row starts below the tallest.
 */
export function packTiles(tiles: HomeTile[], heightOf: (t: HomeTile) => number, startY = 0): HomeLayout {
  const sharesHeight = (t: HomeTile) => t.kind === 'kpi' || !isFitTile(t);
  const out: HomeLayout = {};
  let y = startY;
  for (const row of rowsOf(tiles)) {
    const sharedHeight = Math.max(0, ...row.filter((r) => sharesHeight(r.t)).map((r) => heightOf(r.t)));
    let x = 0;
    for (const { t, w } of row) {
      out[t.key] = { x, y, w, h: sharesHeight(t) ? sharedHeight : heightOf(t) };
      x += w;
    }
    y += Math.max(...row.map((r) => heightOf(r.t)));
  }
  return out;
}

/** Tidy up (spec B6): a stable sort by kind, then packed into rows. Heights go back to their content. */
export function tidyLayout(tiles: HomeTile[], fit: FitRows): HomeLayout {
  const rank = (t: HomeTile) => KIND_ORDER.indexOf(t.kind);
  const sorted = tiles.map((t, i) => ({ t, i })).sort((a, b) => rank(a.t) - rank(b.t) || a.i - b.i).map(({ t }) => t);
  return packTiles(sorted, (t) => tileHeight(t, fit));
}

/** The arrangement when the person has saved none, and after "Reset to job default": the same as Tidy up. */
export function defaultLayout(tiles: HomeTile[], fit: FitRows): HomeLayout {
  return tidyLayout(tiles, fit);
}

function overlaps(a: GridBox, b: GridBox) {
  return a.x < b.x + b.w && a.x + a.w > b.x && a.y < b.y + b.h && a.y + a.h > b.y;
}

/**
 * Make a layout whole after heights changed: in reading order, a box that overlaps one placed before it moves down
 * below it; then any band of rows no tile covers is closed up. Nothing floats up into a gap beside a shorter tile,
 * so a row the person arranged stays a row.
 */
export function settleLayout(layout: HomeLayout): HomeLayout {
  const keys = Object.keys(layout).sort((a, b) => layout[a].y - layout[b].y || layout[a].x - layout[b].x || a.localeCompare(b));
  const placed: Array<[string, HomeBox]> = [];
  for (const k of keys) {
    const box = { ...layout[k] };
    for (let guard = 0; guard < 500; guard += 1) {
      const hit = placed.filter(([, p]) => overlaps(p, box));
      if (!hit.length) break;
      box.y = Math.max(...hit.map(([, p]) => p.y + p.h));
    }
    placed.push([k, box]);
  }
  const bottom = placed.reduce((m, [, b]) => Math.max(m, b.y + b.h), 0);
  const covered = new Array<boolean>(bottom).fill(false);
  for (const [, b] of placed) for (let r = b.y; r < b.y + b.h; r += 1) covered[r] = true;
  const shift: number[] = [];
  let empty = 0;
  for (let r = 0; r <= bottom; r += 1) {
    shift[r] = empty;
    if (r < bottom && !covered[r]) empty += 1;
  }
  return Object.fromEntries(placed.map(([k, b]) => [k, { ...b, y: b.y - shift[b.y] }]));
}

/** Content tiles the person has not sized take their measured height; then the layout is settled. */
export function fitLayout(layout: HomeLayout, tiles: HomeTile[], fit: FitRows): HomeLayout {
  const out: HomeLayout = {};
  for (const t of tiles) {
    const box = layout[t.key];
    if (!box) continue;
    out[t.key] = isFitTile(t) && !box.sized ? { ...box, h: tileHeight(t, fit) } : box;
  }
  return settleLayout(out);
}

function cleanBox(b: unknown): HomeBox | null {
  if (!b || typeof b !== 'object') return null;
  const r = b as Record<string, unknown>;
  const n = (v: unknown) => (typeof v === 'number' && Number.isFinite(v) ? Math.round(v) : null);
  const [x, y, w, h] = [n(r.x), n(r.y), n(r.w), n(r.h)];
  if (x == null || y == null || w == null || h == null) return null;
  const width = Math.max(MIN_W, Math.min(COLS, w));
  const box: HomeBox = { x: Math.max(0, Math.min(COLS - width, x)), y: Math.max(0, y), w: width, h: Math.max(HOME_MIN_H, h) };
  if (r.sized === true) box.sized = true;
  return box;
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
 * What the grid shows: the saved boxes of tiles that still exist (content tiles at their content height unless the
 * person sized them), and tiles the saved layout does not know (a widget added since) packed below them. Without a
 * saved layout, the default.
 */
export function effectiveLayout(tiles: HomeTile[], saved: HomeLayout | null, fit: FitRows): HomeLayout {
  if (!saved) return defaultLayout(tiles, fit);
  const kept: HomeLayout = {};
  const missing: HomeTile[] = [];
  for (const t of tiles) {
    if (saved[t.key]) kept[t.key] = saved[t.key];
    else missing.push(t);
  }
  const settled = fitLayout(kept, tiles, fit);
  const bottom = Object.values(settled).reduce((m, b) => Math.max(m, b.y + b.h), 0);
  return { ...settled, ...packTiles(missing, (t) => tileHeight(t, fit), bottom) };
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
