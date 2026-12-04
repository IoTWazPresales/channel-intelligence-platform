'use client';

/**
 * A dashboard card on the v2 model (S4, S6, S12): its own query (Grafana-style), the dashboard's
 * filters applied by `requestFor`, an always-visible "Not filtered by ..." line, a refetch bar that
 * keeps the previous answer, "First 500 rows", "Data to {vintage}", and the widget menu (full screen,
 * view rows, CSV, PNG, duplicate, promote, remove).
 */

import CloseIcon from '@mui/icons-material/Close';
import DragIndicatorIcon from '@mui/icons-material/DragIndicator';
import EditOutlinedIcon from '@mui/icons-material/EditOutlined';
import {
  Alert,
  Box,
  Button,
  Fade,
  Dialog,
  DialogContent,
  DialogTitle,
  IconButton,
  LinearProgress,
  Popover,
  Snackbar,
  Stack,
  Tooltip,
  Typography,
} from '@mui/material';
import { useTheme } from '@mui/material/styles';
import useMediaQuery from '@mui/material/useMediaQuery';
import { useQuery } from '@tanstack/react-query';
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';

import { formatGroupedInt } from '@/features/settings/moneyFormat';
import { apiGet, safeDisplayError } from '@/lib/api';
import { visuallyHiddenSx } from '@/features/workbench-ui/charts';

import { slotForSeries } from '../chartSlots';
import { FigureAboutButton } from '../FigureAboutButton';
import type { DashboardWidget } from '../types';
import { useBoxHeight } from '../useBoxHeight';
import { WIDGET_CARD_PADDING, WidgetCardHeader, revealWidgetToolsSx } from '../WidgetCardHeader';
import { headingV2 } from '../widgetHeading';
import { useV2Query } from './BuilderData';
import { breakdownLabel, definitionMeasures, modelOf } from './catalog';
import { actualToDateWindow, compareModeLabel, compareWindow, ownedComparison } from './dates';
import { mergeComparison } from './comparison';
import { chartToPng, exportableSvg } from './exportPng';
import { effectiveVisualV2 } from './fit';
import { notFilteredHeadline, requestFor, sparklineGrain, sparklineRequest, withWindow, type NotFiltered, type RequestPlan } from './requestFor';
import type { DashboardRunContext } from './runContext';
import { rowCount, vintageTo } from './shape';
import { downloadBlob, exportFileName, exportToast, tableCols, toCsv } from './table';
import type { CatalogV2, DefinitionV2, V2Measure, V2Request } from './types';
import { useDashboardLayoutKey } from '../DashboardGrid';
import { V2WidgetBody } from './V2WidgetBody';
import { ViewRowsDrawer } from './ViewRowsDrawer';
import { WidgetMenu, type WidgetAction } from './WidgetMenu';

export type CardActions = {
  onEdit?: () => void;
  onDuplicate?: () => void;
  onPromote?: () => void;
  onDelete?: () => void;
};

export function NotFilteredLine({ items, testId }: { items: NotFiltered[]; testId: string }) {
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  const headline = notFilteredHeadline(items);
  if (!headline) return null;
  return (
    <Box sx={{ px: 1, pb: 0.25 }} data-testid={testId} data-keys={items.map((i) => i.key).join(',')}>
      <Typography variant="caption" sx={{ color: 'warning.main', display: 'block', lineHeight: 1.35 }} component="div">
        <Box component="span" aria-hidden sx={{ mr: 0.5 }}>
          ⚠
        </Box>
        {headline}
        {items.length > 1 ? (
          <>
            {' '}
            <Button
              size="small"
              variant="text"
              onClick={(e) => setAnchor(e.currentTarget)}
              sx={{ minWidth: 0, p: 0, fontSize: 'inherit', verticalAlign: 'baseline', textDecoration: 'underline' }}
              data-testid={`${testId}-why`}
            >
              Why?
            </Button>
          </>
        ) : null}
      </Typography>
      <Popover open={Boolean(anchor)} anchorEl={anchor} onClose={() => setAnchor(null)} anchorOrigin={{ vertical: 'bottom', horizontal: 'left' }}>
        <Box component="ul" sx={{ m: 0, p: 2, pl: 3, maxWidth: 360 }}>
          {items.map((i) => (
            <li key={i.key}>
              <Typography variant="body2">
                <strong>{i.label}:</strong> {i.reason}
              </Typography>
            </li>
          ))}
        </Box>
      </Popover>
    </Box>
  );
}

function aboutText(catalog: CatalogV2 | null | undefined, def: DefinitionV2): string {
  const ms = definitionMeasures(catalog, def);
  const model = modelOf(catalog, ms[0]?.model);
  const by = (def.query.breakdowns ?? []).map((b) => (b === 'period' ? `period (${def.query.period?.grain ?? 'default'})` : breakdownLabel(catalog, b).toLowerCase()));
  const what = ms.map((m) => m.label).join(', ') || def.query.measures.join(', ');
  return `${what}${model ? ` from ${model.label}` : ' (governed metric)'}${by.length ? `, by ${by.join(', ')}` : ''}.`;
}

export function V2WidgetCard({
  widget,
  def,
  catalog,
  ctx,
  dashboardName,
  actions,
  dragHandle = true,
  onFit,
  centerBody = false,
  presentation = 'card',
  fit: sizedToContent = false,
}: {
  widget: DashboardWidget;
  def: DefinitionV2;
  catalog: CatalogV2 | null | undefined;
  ctx: DashboardRunContext;
  dashboardName: string;
  actions: CardActions;
  dragHandle?: boolean;
  /** Grow the grid cell when the answer is longer than the cell. */
  onFit?: (span: { w: number; h: number }) => void;
  /** Centre a body shorter than its box vertically (a row of mixed heights). */
  centerBody?: boolean;
  /**
   * `tile`: a KPI drawn as its bare headline tile (it carries its own label), with the widget menu over its corner and
   * no card header or footer; its trend line is drawn even when the widget did not ask for one. Other visuals ignore it.
   */
  presentation?: 'card' | 'tile';
  /** Sized to content (the Overview home grid): the body is not stretched or centred and is marked `data-fit-content`. */
  fit?: boolean;
}) {
  const theme = useTheme();
  const reduceMotion = useMediaQuery('(prefers-reduced-motion: reduce)');
  const onLayoutKey = useDashboardLayoutKey();
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const boxHeight = useBoxHeight(bodyRef);
  const menuButtonRef = useRef<HTMLButtonElement | null>(null);
  const closeFullRef = useRef<HTMLButtonElement | null>(null);
  const [full, setFull] = useState(false);
  const [rowsOpen, setRowsOpen] = useState(false);
  const [toast, setToast] = useState<string | null>(null);
  const plan = useMemo(
    () => requestFor(def, { catalog, filters: ctx.filters, window: ctx.window, required: ctx.required, names: ctx.names }),
    [def, catalog, ctx.filters, ctx.window, ctx.required, ctx.names],
  );
  const measures = definitionMeasures(catalog, def);
  const visual = effectiveVisualV2(widget.visual, measures, def.query.breakdowns ?? []);
  const targetTile = visual === 'kpi' && Boolean(def.display?.target?.period);
  const dayQ = useQuery({
    queryKey: ['auth', 'tenant-commercial-profile'],
    enabled: targetTile,
    queryFn: ({ signal }) => apiGet<{ reporting_today?: string | null }>('/api/v1/auth/tenant-commercial-profile', { signal }),
  });
  const mainRequest: V2Request | null = plan.status !== 'ready'
    ? null
    : !targetTile
      ? plan.request
      : !dayQ.isSuccess
        ? null
        : (() => {
            const bounded = actualToDateWindow(plan.window, dayQ.data?.reporting_today ?? null);
            return bounded ? withWindow(plan.request, bounded) : null;
          })();
  const main = useV2Query(mainRequest);

  const first = measures[0];
  const isKpi = visual === 'kpi';
  const seriesCompare = Boolean(def.display?.compare) && ['bar', 'line', 'area', 'table'].includes(visual);
  const owned = isKpi ? ownedComparison(plan.status === 'ready' ? plan.window : null, def.display?.kpi?.mode) : { owned: false as const, window: null };
  const comparisonWindow = owned.owned
    ? owned.window
    : def.dashboard?.fixed_window && plan.status === 'ready'
      ? compareWindow(plan.window, ctx.compareMode)
      : ctx.compare;
  const compareLabel = owned.owned ? compareModeLabel(def.display?.kpi?.mode) ?? ctx.compareLabel : ctx.compareLabel;
  const compareReq: V2Request | null =
    ((isKpi && def.display?.kpi?.compare) || seriesCompare) && plan.status === 'ready' && plan.window && comparisonWindow ? withWindow(plan.request, comparisonWindow) : null;
  const bareTile = presentation === 'tile' && isKpi;
  const grain = isKpi && (def.display?.kpi?.sparkline || bareTile) ? sparklineGrain(first, plan) : false;
  const sparkReq: V2Request | null = grain !== false && mainRequest ? sparklineRequest(mainRequest, grain) : null;
  const compareQ = useV2Query(compareReq, { tag: 'compare' });
  const sparkQ = useV2Query(sparkReq, { tag: 'sparkline' });

  const data = main.data;
  useEffect(() => {
    if (!onFit || !data?.ok) return;
    const box = widget.layout_json || {};
    const top = def.display?.top_n;
    const next = slotForSeries(
      visual,
      data.rows.length,
      { w: typeof box.w === 'number' ? box.w : 6, h: typeof box.h === 'number' ? box.h : 8 },
      typeof top === 'number' ? top : undefined,
    );
    if (next) onFit(next);
  }, [data, def.display, onFit, visual, widget.layout_json]);
  const filterCaption = plan.status === 'ready' ? plan.filterCaption : ctx.filterCaption;
  // One heading (board D2): grain · scope · range under the title; a generated title shows the measure alone.
  const heading = headingV2(widget.title, catalog, def, {
    window: plan.status === 'ready' ? plan.window : ctx.window,
    filters: plan.status === 'ready' ? plan.filterParts : [],
  });
  const compared = useMemo(() => seriesCompare && compareReq && plan.status === 'ready' && data?.ok && !main.isPlaceholderData && compareQ.data?.ok && !compareQ.isPlaceholderData
    ? mergeComparison(data, compareQ.data, def, plan.window, comparisonWindow, ctx.compareLabel ?? 'previous period') : null,
    [seriesCompare, compareReq, plan, data, main.isPlaceholderData, compareQ.data, compareQ.isPlaceholderData, def, comparisonWindow, ctx.compareLabel]);
  const exportData = compared?.ok ? compared.response : data;
  // A previous answer stays visible during refresh, but must never be downloaded under new filters.
  const exportReady = plan.status === 'ready' && Boolean(data?.ok) && !main.isPlaceholderData && (!seriesCompare || !compareReq || Boolean(compared?.ok));
  const vintage = vintageTo(data);
  const refetching = main.isFetching && Boolean(data);
  const total = rowCount(data);

  const exportCsv = () => {
    if (!exportReady || !exportData?.ok) return;
    const cols = tableCols(exportData);
    downloadBlob(new Blob([toCsv(cols, exportData.rows)], { type: 'text/csv;charset=utf-8' }), exportFileName(dashboardName, widget.title, 'csv'));
    setToast(compared?.ok ? `Exported ${exportData.rows.length} comparison rows.${exportData.truncated ? ' Some rows were not returned; narrow the filters.' : ''}` : exportToast(exportData.rows.length, total, exportData.truncated));
  };
  const exportPng = async () => {
    if (!exportReady || !bodyRef.current) return;
    // Enabled only when the body holds exactly one Recharts drawing (checked at click: the DOM is live).
    const { reason } = exportableSvg(bodyRef.current);
    if (reason) {
      setToast(reason);
      return;
    }
    const blob = await chartToPng(bodyRef.current, {
      title: widget.title,
      caption: `${filterCaption}${vintage ? ` · Data to ${vintage}` : ''}${compared?.ok ? ` · ${compared.note}` : ''}`,
      background: theme.palette.background.paper,
      text: theme.palette.text.primary,
      muted: theme.palette.text.secondary,
    });
    if (blob) downloadBlob(blob, exportFileName(dashboardName, widget.title, 'png'));
    else setToast('The chart image could not be drawn; use CSV.');
  };

  const menu: WidgetAction[] = [
    { id: 'duplicate', label: 'Duplicate', onClick: () => actions.onDuplicate?.(), disabledReason: actions.onDuplicate ? null : 'Not available here.' },
    { id: 'fullscreen', label: 'Full screen', onClick: () => setFull(true) },
    {
      id: 'view-rows',
      label: 'View rows',
      onClick: () => setRowsOpen(true),
      disabledReason: plan.status === 'ready' ? null : 'Set the filters this widget needs first.',
    },
    { id: 'export-csv', label: 'Export CSV', onClick: exportCsv, disabledReason: exportReady ? null : 'Wait for the current filters to finish before exporting.' },
    {
      id: 'export-png',
      label: 'Export image (PNG)',
      onClick: () => void exportPng(),
      disabledReason: visual === 'kpi' || visual === 'table' || visual === 'pivot' ? 'Image export is for charts; use CSV.' : exportReady ? null : 'Wait for the current filters to finish before exporting.',
    },
    { id: 'promote', label: 'Promote to report', onClick: () => actions.onPromote?.(), dividerBefore: true, disabledReason: actions.onPromote ? null : 'Not available here.' },
    {
      id: 'remove',
      label: 'Remove',
      onClick: () => actions.onDelete?.(),
      disabledReason: actions.onDelete ? null : 'Not available here.',
      confirm: { title: 'Remove this widget?', body: `"${widget.title}" leaves this dashboard. A promoted report stays.`, confirmLabel: 'Remove' },
    },
  ];

  const body = (height?: number, fit?: number): ReactNode => {
    if (plan.status === 'blocked') {
      return (
        <Alert severity="info" variant="outlined" data-testid={`dashboard-widget-blocked-${widget.id}`}>
          {plan.message}
        </Alert>
      );
    }
    if (targetTile && dayQ.isError) {
      return (
        <Alert severity="warning" variant="outlined" data-testid={`dashboard-widget-target-unavailable-${widget.id}`}>
          {safeDisplayError(dayQ.error)}
        </Alert>
      );
    }
    if (targetTile && plan.status === 'ready' && dayQ.isSuccess && !mainRequest) {
      const day = dayQ.data?.reporting_today;
      const beforeStart = Boolean(day && plan.window?.from && day < plan.window.from);
      return (
        <Alert severity="info" variant="outlined" data-testid={`dashboard-widget-target-unavailable-${widget.id}`}>
          {beforeStart ? 'No actual for this period.' : 'The reporting day is not available.'}
        </Alert>
      );
    }
    return (
      <V2WidgetBody
        def={def}
        visual={widget.visual}
        catalog={catalog}
        result={data}
        loading={main.isLoading || (targetTile && dayQ.isLoading)}
        error={main.isError ? main.error : null}
        onRetry={() => void main.refetch()}
        kpi={isKpi ? { compare: main.isPlaceholderData || compareQ.isPlaceholderData ? undefined : compareQ.data, compareLabel, sparkline: main.isPlaceholderData || sparkQ.isPlaceholderData ? undefined : sparkQ.data } : undefined}
        comparison={seriesCompare && compareReq && plan.status === 'ready' ? { result: main.isPlaceholderData || compareQ.isPlaceholderData ? undefined : compareQ.data, window: plan.window, previousWindow: comparisonWindow,
          label: compareLabel ?? 'previous period', loading: compareQ.isFetching, stale: main.isPlaceholderData || compareQ.isPlaceholderData, error: compareQ.isError ? compareQ.error : undefined } : undefined}
        // The subtitle gives the range in words; a bare tile has no subtitle, so it keeps the dates here.
        caption={plan.caption || (bareTile ? filterCaption : undefined)}
        onSelect={ctx.onSelect}
        selectedKeys={ctx.selectedKeys}
        emptyContext={def.dashboard ? `under ${filterCaption}` : ctx.emptyContext}
        onClearFilters={ctx.hasActiveFilters && !def.dashboard ? ctx.onClearFilters : undefined}
        testKey={widget.id}
        chartHeight={height}
        fitHeight={fit}
        kpiLabel={bareTile ? widget.title : undefined}
        cardTitle={heading.title}
        kpiSized={sizedToContent && !bareTile}
      />
    );
  };

  const footer = (
    <Stack direction="row" spacing={1} sx={{ pt: 0.75, minHeight: 18 }} alignItems="center">
      {/* Kept for assistive technology and tests: the exact window; the subtitle says it in words. */}
      {filterCaption ? (
        <Box component="span" sx={visuallyHiddenSx} data-testid={`dashboard-widget-range-${widget.id}`}>
          {filterCaption}
        </Box>
      ) : null}
      {data?.ok && data.truncated ? (
        <Typography variant="caption" color="text.secondary" data-testid={`dashboard-widget-truncated-${widget.id}`}>
          First {formatGroupedInt(data.rows.length)} rows
        </Typography>
      ) : null}
      <Box sx={{ flex: 1 }} />
      {vintage ? (
        <Typography variant="caption" color="text.secondary" data-testid={`dashboard-widget-vintage-${widget.id}`}>
          Data to {vintage}
        </Typography>
      ) : null}
    </Stack>
  );

  const overlays = (
    <>
      {rowsOpen ? (
        <ViewRowsDrawer open={rowsOpen} onClose={() => setRowsOpen(false)} def={def} plan={plan} catalog={catalog} title={widget.title} dashboardName={dashboardName} />
      ) : null}
      <Snackbar open={Boolean(toast)} autoHideDuration={4000} onClose={() => setToast(null)} message={toast ?? ''} />
    </>
  );

  if (bareTile) {
    return (
      <Box sx={{ height: '100%', position: 'relative', minWidth: 0 }} data-testid={`dashboard-widget-${widget.id}`} data-engine="v2" data-presentation="tile">
        {refetching ? <LinearProgress sx={{ position: 'absolute', top: 0, left: 0, right: 0, height: 2, zIndex: 1 }} aria-label="Updating" data-testid={`dashboard-widget-refetch-${widget.id}`} /> : null}
        <NotFilteredLine items={plan.notFiltered} testId={`dashboard-widget-not-filtered-${widget.id}`} />
        <Box ref={bodyRef} sx={{ height: '100%' }}>
          {body()}
        </Box>
        <Box sx={{ position: 'absolute', top: 4, right: 4, zIndex: 1 }}>
          <WidgetMenu widgetId={widget.id} title={widget.title} actions={menu.filter((a) => a.id !== 'fullscreen' && a.id !== 'export-png')} buttonRef={menuButtonRef} />
        </Box>
        {overlays}
      </Box>
    );
  }

  return (
    <Box
      sx={{ height: '100%', display: 'flex', flexDirection: 'column', overflow: 'hidden', position: 'relative', border: 1, borderColor: 'divider', borderRadius: 1, bgcolor: 'background.paper', p: WIDGET_CARD_PADDING, ...revealWidgetToolsSx }}
      data-testid={`dashboard-widget-${widget.id}`}
      data-engine="v2"
    >
      {refetching ? <LinearProgress sx={{ position: 'absolute', top: 0, left: 0, right: 0, height: 2 }} aria-label="Updating" data-testid={`dashboard-widget-refetch-${widget.id}`} /> : null}
      <WidgetCardHeader
        id={widget.id}
        title={heading.title}
        subtitle={heading.subtitle}
        tools={
      <>
        {dragHandle ? (
          <Box
            component="span"
            className="dashboard-widget-drag"
            role="button"
            tabIndex={onLayoutKey ? 0 : undefined}
            aria-label={onLayoutKey ? `Move ${widget.title}. Arrow keys move it. Shift and arrow keys resize it.` : `Drag ${widget.title}`}
            aria-keyshortcuts={onLayoutKey ? 'ArrowLeft ArrowRight ArrowUp ArrowDown' : undefined}
            onKeyDown={onLayoutKey ? (event) => onLayoutKey(widget.id, event) : undefined}
            data-testid={`dashboard-widget-drag-${widget.id}`}
            sx={{ cursor: 'grab', display: 'inline-flex', color: 'text.secondary', '&:focus-visible': { outline: '2px solid', outlineColor: 'primary.main', outlineOffset: 1 } }}
          >
            <DragIndicatorIcon fontSize="small" />
          </Box>
        ) : null}
        <FigureAboutButton testId={`dashboard-widget-about-${widget.id}`}>
          <Typography variant="body2">
            {aboutText(catalog, def)}
            {plan.status === 'ready' && plan.applied.length ? ` Filtered by ${plan.applied.map((k) => breakdownLabel(catalog, k).toLowerCase()).join(', ')}.` : ''}
          </Typography>
        </FigureAboutButton>
        {actions.onEdit ? (
          <Tooltip title="Edit">
            <IconButton size="small" aria-label={`Edit ${widget.title}`} onClick={actions.onEdit} data-testid={`dashboard-widget-edit-${widget.id}`}>
              <EditOutlinedIcon fontSize="small" />
            </IconButton>
          </Tooltip>
        ) : null}
        <WidgetMenu widgetId={widget.id} title={widget.title} actions={menu} buttonRef={menuButtonRef} />
      </>
        }
      />
      <NotFilteredLine items={plan.notFiltered} testId={`dashboard-widget-not-filtered-${widget.id}`} />
      <Fade in appear timeout={reduceMotion ? 0 : 420} key={main.isLoading && !data ? 'loading' : 'shown'}>
        <Box ref={bodyRef} sx={{ flex: 1, minHeight: 0, overflowY: 'auto', ...(centerBody && !sizedToContent ? { display: 'flex', flexDirection: 'column' } : {}) }}>
          {/* Auto margins centre a shorter body and fall to zero when it overflows, so nothing is clipped at the top. */}
          {sizedToContent ? (
            <Box data-fit-content sx={{ minWidth: 0 }}>
              {body()}
            </Box>
          ) : centerBody ? (
            <Box sx={{ my: 'auto', minWidth: 0 }}>{body(undefined, boxHeight)}</Box>
          ) : (
            body(undefined, boxHeight)
          )}
        </Box>
      </Fade>
      {footer}

      <Dialog fullScreen open={full} onClose={() => setFull(false)} data-testid={`dashboard-widget-fullscreen-${widget.id}`}
        slotProps={{ transition: {
          // Menu focus restoration can run after the dialog mounts. Move focus once
          // its transition finishes, then restore the stable trigger on closing.
          onEntered: () => closeFullRef.current?.focus(),
          onExited: () => menuButtonRef.current?.focus(),
        } }}>
        <DialogTitle sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
          <Box sx={{ flex: 1, minWidth: 0 }}>
            {heading.title}
            <Typography variant="caption" color="text.secondary" display="block">
              {heading.subtitle}
            </Typography>
          </Box>
          <IconButton ref={closeFullRef} aria-label="Close full screen" onClick={() => setFull(false)}>
            <CloseIcon />
          </IconButton>
        </DialogTitle>
        <NotFilteredLine items={plan.notFiltered} testId={`dashboard-widget-not-filtered-full-${widget.id}`} />
        <DialogContent sx={{ display: 'flex', flexDirection: 'column' }}>
          <Box sx={{ flex: 1, minHeight: 0 }}>{full ? body(typeof window !== 'undefined' ? Math.max(320, window.innerHeight - 160) : 600) : null}</Box>
          {footer}
        </DialogContent>
      </Dialog>
      {overlays}
    </Box>
  );
}
