'use client';

import type { ColDef, ColumnState, GridApi, GridOptions } from 'ag-grid-community';
import { useCallback, useEffect, useMemo, useState } from 'react';

import type { FactColumnPickerProps } from '@/features/workbench-ui/useFactColumns';

export type PriceMatrixColumn<Row> = ColDef<Row> & { colId: string; headerName: string };

type ColumnLayout = { colId: string; hide: boolean; pinned: 'left' | 'right' | null };

function columnLayout(column: Pick<ColumnState, 'colId' | 'hide' | 'pinned'>): ColumnLayout {
  return {
    colId: column.colId,
    hide: column.hide === true,
    pinned: column.pinned === 'left' || column.pinned === 'right' ? column.pinned : null,
  };
}

function readLayout(storageKey: string | null): ColumnLayout[] {
  if (!storageKey) return [];
  try {
    const decoded: unknown = JSON.parse(window.localStorage.getItem(storageKey) ?? 'null');
    if (!Array.isArray(decoded)) return [];
    const byId = new Map<string, ColumnLayout>();
    for (const column of decoded) {
      if (typeof column?.colId === 'string') byId.set(column.colId, columnLayout(column));
    }
    return [...byId.values()];
  } catch {
    return [];
  }
}

function applyLayout<Row>(columns: PriceMatrixColumn<Row>[], layout: ColumnLayout[]) {
  const remaining = new Map(columns.map((column) => [column.colId, { ...column, ...columnLayout(column) }]));
  const ordered: PriceMatrixColumn<Row>[] = [];
  for (const state of layout) {
    const column = remaining.get(state.colId);
    if (!column) continue;
    ordered.push({ ...column, ...state });
    remaining.delete(state.colId);
  }
  return [...ordered, ...remaining.values()];
}

/** A customer or spec can leave the current response and return to the same layout later. */
function mergeLayout(previous: ColumnLayout[], current: ColumnLayout[]): ColumnLayout[] {
  const currentIds = new Set(current.map(({ colId }) => colId));
  let next = 0;
  const merged = previous.map((column) => (currentIds.has(column.colId) ? current[next++] : column));
  return [...merged, ...current.slice(next)];
}

export function usePriceMatrixColumns<Row>(
  columns: PriceMatrixColumn<Row>[],
  viewerScope: string | null,
  gridReady: boolean,
  loading: boolean,
) {
  const gridId = 'price-matrix';
  const storageKey = viewerScope && `cip.grid.${gridId}.${viewerScope}.columns.v1`;
  // The matrix workspace remounts when the viewer changes.
  const [layout, setLayout] = useState(() => readLayout(storageKey));
  const [open, setOpen] = useState(false);

  useEffect(() => {
    if (!storageKey) return;
    try {
      window.localStorage.setItem(storageKey, JSON.stringify(layout));
    } catch {
      /* Column controls remain usable if browser storage is unavailable. */
    }
  }, [layout, storageKey]);

  const visibleLayout = useMemo(() => applyLayout(columns, layout), [columns, layout]);

  const captureGridLayout = useCallback((api: GridApi<Row>) => {
    if (api.isDestroyed()) return;
    const current = api.getColumnState().map(columnLayout);
    setLayout((previous) => {
      const next = mergeLayout(previous, current);
      const unchanged = next.length === previous.length && next.every((column, index) => {
        const old = previous[index];
        return column.colId === old.colId && column.hide === old.hide && column.pinned === old.pinned;
      });
      return unchanged ? previous : next;
    });
  }, []);

  const gridEvents = useMemo<Pick<GridOptions<Row>, 'onColumnMoved' | 'onColumnPinned' | 'onColumnVisible'>>(
    () => ({
      onColumnMoved: ({ api, finished, source }) => {
        if (finished && (source === 'uiColumnMoved' || source === 'api')) captureGridLayout(api);
      },
      onColumnPinned: ({ api, source }) => {
        if (source === 'api') captureGridLayout(api);
      },
      onColumnVisible: ({ api, source }) => {
        if (source === 'api') captureGridLayout(api);
      },
    }),
    [captureGridLayout],
  );

  const pickerProps: FactColumnPickerProps = {
    open,
    onClose: () => setOpen(false),
    gridId,
    items: visibleLayout.map(({ colId, headerName }) => ({
      field: colId,
      label: headerName,
      group: colId === 'product' || colId === 'sales_model_name' ? 'identity' : 'fact',
      default_hidden: colId.startsWith('spec:'),
    })),
    selected: visibleLayout.filter((column) => !column.hide).map((column) => column.colId),
    onToggle: (colId, visible) => {
      setLayout((previous) => {
        const current = applyLayout(columns, previous).map(columnLayout);
        return mergeLayout(previous, current.map((column) =>
          column.colId === colId ? { ...column, hide: !visible } : column,
        ));
      });
    },
    onReset: () => setLayout([]),
    gridReady,
    loading,
  };

  return {
    columnDefs: visibleLayout,
    gridEvents,
    pickerProps,
    openPicker: () => setOpen(true),
    visibleSpecCount: visibleLayout.filter((column) => column.colId.startsWith('spec:') && !column.hide).length,
  };
}
