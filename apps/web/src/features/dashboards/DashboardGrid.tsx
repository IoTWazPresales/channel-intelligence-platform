'use client';

import type { KeyboardEvent as ReactKeyboardEvent, ReactNode } from 'react';
import { createContext, useContext, useMemo, useRef } from 'react';
import type { Compactor, Layout, LayoutItem } from 'react-grid-layout';
import ReactGridLayout, { useContainerWidth, verticalCompactor } from 'react-grid-layout';

import 'react-grid-layout/css/styles.css';
import 'react-resizable/css/styles.css';

import type { DashboardWidget } from './types';

type Props = {
  widgets: DashboardWidget[];
  onLayoutPersist: (next: Array<{ id: number; layout: { x: number; y: number; w: number; h: number } }>) => void;
  renderWidget: (widget: DashboardWidget) => ReactNode;
};

/** Below this container width, widgets stack full-width. The saved 12-column layout is not rewritten. */
export const DASHBOARD_STACK_BELOW = 720;

const COLS = 12;
const MIN_W = 3;
const MIN_H = 4;

export type GridBox = { x: number; y: number; w: number; h: number };
export type SavedLayout<K extends string | number = number> = { id: K; layout: GridBox };

function overlaps(a: GridBox, b: GridBox) {
  return a.x < b.x + b.w && a.x + a.w > b.x && a.y < b.y + b.h && a.y + a.h > b.y;
}

/**
 * Keyboard equivalent of a drag or resize. Arrows move by one cell. Shift+arrows resize.
 * Returns null when the key is not a layout key or the box cannot move.
 */
export function nudgeLayout<K extends string | number>(items: SavedLayout<K>[], id: K, action: string, minH = MIN_H): SavedLayout<K>[] | null {
  const current = items.find((item) => item.id === id);
  if (!current) return null;
  const box = { ...current.layout };
  if (action === 'left') box.x -= 1;
  else if (action === 'right') box.x += 1;
  else if (action === 'up') box.y -= 1;
  else if (action === 'down') box.y += 1;
  else if (action === 'wider') box.w += 1;
  else if (action === 'narrower') box.w -= 1;
  else if (action === 'taller') box.h += 1;
  else if (action === 'shorter') box.h -= 1;
  else return null;
  box.w = Math.max(MIN_W, Math.min(box.w, COLS));
  box.h = Math.max(minH, box.h);
  box.x = Math.max(0, Math.min(box.x, COLS - box.w));
  box.y = Math.max(0, box.y);
  const unchanged =
    box.x === current.layout.x && box.y === current.layout.y && box.w === current.layout.w && box.h === current.layout.h;
  if (unchanged) return null;
  let placed = { ...box };
  const others = items.filter((item) => item.id !== id);
  for (let guard = 0; guard < 40 && others.some((item) => overlaps(placed, item.layout)); guard += 1) {
    placed = { ...placed, y: placed.y + 1 };
  }
  return items.map((item) => (item.id === id ? { ...item, layout: placed } : item));
}

/** The arrow key a grip received, as a `nudgeLayout` action; null for any other key. */
export function layoutKeyAction(event: Pick<ReactKeyboardEvent, 'key' | 'shiftKey'>): string | null {
  const action = (
    {
      ArrowLeft: event.shiftKey ? 'narrower' : 'left',
      ArrowRight: event.shiftKey ? 'wider' : 'right',
      ArrowUp: event.shiftKey ? 'shorter' : 'up',
      ArrowDown: event.shiftKey ? 'taller' : 'down',
    } as Record<string, string>
  )[event.key];
  return action ?? null;
}

type LayoutKeyHandler = (id: number | string, event: ReactKeyboardEvent) => void;
const LayoutKeyContext = createContext<LayoutKeyHandler | null>(null);

export function useDashboardLayoutKey() {
  return useContext(LayoutKeyContext);
}

export function layoutForWidth(items: LayoutItem[], width: number): LayoutItem[] {
  if (width <= 0 || width >= DASHBOARD_STACK_BELOW) return items;
  let y = 0;
  return items.map((item) => {
    const next: LayoutItem = { ...item, x: 0, y, w: 12 };
    y += item.h;
    return next;
  });
}

function itemLayout(w: DashboardWidget, index: number): LayoutItem {
  const l = w.layout_json || {};
  return {
    i: String(w.id),
    x: typeof l.x === 'number' ? l.x : (index % 2) * 6,
    y: typeof l.y === 'number' ? l.y : Math.floor(index / 2) * 8,
    w: typeof l.w === 'number' ? l.w : 6,
    h: typeof l.h === 'number' ? l.h : 8,
    minW: MIN_W,
    minH: MIN_H,
  };
}

export type LayoutGridItem = { key: string; box: GridBox };

/**
 * The 12-column grid itself (react-grid-layout, vertical compaction, 36 px rows, 8 px gaps), keyed by string.
 * Dragging (by any `.dashboard-widget-drag` grip) and resizing are on only while `editable`; other boxes move out
 * of the way. Arrow keys on a grip call `nudgeLayout`. `onChange` gets every box after a drag, a resize or a key.
 * `keyOf` turns the id a card hands its grip (a widget's number) into the grid key.
 * `compactor` (default vertical compaction) and `minH` (default 4 rows) are the grid's own; `onResized` gets the key of a
 * box the person resized (by its handle or by Shift+arrows), so a caller can keep that height.
 */
export function LayoutGrid({
  items,
  editable,
  onChange,
  render,
  keyOf = (id) => String(id),
  debounceMs = 0,
  compactor = verticalCompactor,
  minH = MIN_H,
  onResized,
}: {
  items: LayoutGridItem[];
  editable: boolean;
  onChange: (next: LayoutGridItem[]) => void;
  render: (key: string) => ReactNode;
  keyOf?: (id: number | string) => string;
  /** Wait this long after the last change before calling `onChange` (a save on every frame would flood the server). */
  debounceMs?: number;
  compactor?: Compactor;
  minH?: number;
  onResized?: (key: string) => void;
}) {
  const { width, containerRef, mounted } = useContainerWidth();
  const skipMount = useRef(true);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const saved = useMemo<LayoutItem[]>(
    () => items.map((it) => ({ i: it.key, x: it.box.x, y: it.box.y, w: it.box.w, h: it.box.h, minW: MIN_W, minH })),
    [items, minH],
  );
  const layout = useMemo(() => layoutForWidth(saved, width), [saved, width]);
  const stacked = width > 0 && width < DASHBOARD_STACK_BELOW;
  const live = editable && !stacked;
  const emit = (next: LayoutGridItem[]) => {
    if (timer.current) clearTimeout(timer.current);
    if (debounceMs <= 0) onChange(next);
    else timer.current = setTimeout(() => onChange(next), debounceMs);
  };
  const onLayoutKey: LayoutKeyHandler = (id, event) => {
    if (!live) return;
    const action = layoutKeyAction(event);
    if (!action) return;
    event.preventDefault();
    const key = keyOf(id);
    const next = nudgeLayout(
      items.map((it) => ({ id: it.key, layout: it.box })),
      key,
      action,
      minH,
    );
    if (!next) return;
    if (action === 'taller' || action === 'shorter' || action === 'wider' || action === 'narrower') onResized?.(key);
    onChange(next.map((n) => ({ key: n.id, box: n.layout })));
  };

  return (
    <LayoutKeyContext.Provider value={editable ? onLayoutKey : null}>
      <div ref={containerRef} style={{ width: '100%' }}>
        {mounted && width > 0 && (
          <ReactGridLayout
            width={width}
            layout={layout}
            gridConfig={{ cols: COLS, rowHeight: 36, margin: [8, 8] }}
            dragConfig={{ enabled: live, handle: '.dashboard-widget-drag' }}
            resizeConfig={{ enabled: live }}
            compactor={compactor}
            onResizeStart={(_layout: Layout, _old: LayoutItem | null, item: LayoutItem | null) => {
              if (live && item) onResized?.(item.i);
            }}
            onResizeStop={(_layout: Layout, _old: LayoutItem | null, item: LayoutItem | null) => {
              if (live && item) onResized?.(item.i);
            }}
            onLayoutChange={(next: Layout) => {
              // The first call is the mount (or the stacked view) reporting its own layout, not a change by the person.
              const first = skipMount.current;
              if (!stacked) skipMount.current = false;
              if (!live || first) return;
              emit(next.map((item) => ({ key: item.i, box: { x: item.x, y: item.y, w: item.w, h: item.h } })));
            }}
          >
            {items.map((it) => (
              <div key={it.key}>{render(it.key)}</div>
            ))}
          </ReactGridLayout>
        )}
      </div>
    </LayoutKeyContext.Provider>
  );
}

/** The dashboard editor's grid: widget ids as keys, positions from `layout_json`, always editable. */
export function DashboardGrid({ widgets, onLayoutPersist, renderWidget }: Props) {
  const items = useMemo(
    () => widgets.map((w, i) => {
      const l = itemLayout(w, i);
      return { key: l.i, box: { x: l.x, y: l.y, w: l.w, h: l.h } };
    }),
    [widgets],
  );
  const byKey = useMemo(() => new Map(widgets.map((w) => [String(w.id), w])), [widgets]);
  return (
    <LayoutGrid
      items={items}
      editable
      debounceMs={400}
      onChange={(next) => onLayoutPersist(next.map((n) => ({ id: Number(n.key), layout: n.box })))}
      render={(key) => {
        const w = byKey.get(key);
        return w ? renderWidget(w) : null;
      }}
    />
  );
}
