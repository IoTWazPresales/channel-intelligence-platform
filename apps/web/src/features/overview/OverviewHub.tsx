'use client';

import AddIcon from '@mui/icons-material/Add';
import { Alert, Box, Button, Stack, Typography, useMediaQuery } from '@mui/material';
import { useTheme } from '@mui/material/styles';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import NextLink from 'next/link';
import { useRouter } from 'next/navigation';
import { useMemo, useState, type ReactNode } from 'react';

import type { BriefSignal } from '@/features/brief/BriefSignalRow';
import { fetchCatalogV2 } from '@/features/dashboards/builder/api';
import { NO_FILTERS } from '@/features/dashboards/builder/runContext';
import { LayoutGrid } from '@/features/dashboards/DashboardGrid';
import { DashboardWidgetCard } from '@/features/dashboards/DashboardWidgetCard';
import { useDashboardList } from '@/features/dashboards/dashboardList';
import type { CatalogResponse, DashboardWidget } from '@/features/dashboards/types';
import { StartWorkPanel } from '@/features/overview/StartWorkPanel';
import { MyAccountsScopeInline } from '@/features/shell/MyAccountsBar';
import { useCurrentUser } from '@/features/shell/useCurrentUser';
import { DomainHeader } from '@/features/workbench-ui/DomainHeader';
import { PanelRow } from '@/features/workbench-ui/Panel';
import { apiDelete, apiGet, apiPut, safeDisplayError } from '@/lib/api';
import { briefSignalsQueryKey } from '@/lib/myAccounts';
import { useMyAccountsChoice } from '@/lib/useMyAccountsCleared';

import { HomeDashboardSelect, JobDefaultSelect, useHomeDashboardId } from './HomeDashboardControls';
import { pickHome } from './homeDashboard';
import {
  HOME_GRID_KEY,
  HOME_GRID_URL,
  effectiveLayout,
  homeTiles,
  savedFor,
  splitHome,
  stackOrder,
  tidyLayout,
  tileKeyOf,
  withDashboard,
  defaultLayout,
  type HomeGridResponse,
  type HomeLayout,
  type HomeTile,
} from './homeLayout';
import { AddTargetTile, HomeTileFrame, NeedsAttentionTile, PinnedReportsTile, type SavedReportItem } from './HomeTiles';
import { StockHealthPanel } from './StockHealthPanel';
import { useClientReady } from './useClientReady';

type BriefSignalsResponse = {
  as_of: string;
  read: string;
  signals: BriefSignal[];
  signal_count?: number;
};

/** Pixel height of a dashboard grid cell `rows` tall (rowHeight 36, gap 8), kept to a readable range. Used by the phone column. */
export function overviewCardHeight(rows: number | undefined): number {
  const r = typeof rows === 'number' && rows > 0 ? rows : 8;
  return Math.min(520, Math.max(220, r * 36 + (r - 1) * 8));
}

export function homeGridQueryKey(me: { id?: string; tenant_id?: string | null } | null | undefined) {
  return ['me', 'ui-layout', me?.tenant_id ?? null, me?.id ?? null, HOME_GRID_KEY] as const;
}

const BUILT_IN_LABEL: Record<string, string> = { attention: 'Needs attention', stock: 'Stock health', pinned: 'Pinned reports' };

export function OverviewHub() {
  const theme = useTheme();
  const isPhone = useMediaQuery(theme.breakpoints.down('md'));
  const router = useRouter();
  const ready = useClientReady();
  const qc = useQueryClient();
  const { data: me } = useCurrentUser();
  const accountsChoice = useMyAccountsChoice();
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<HomeLayout | null>(null);

  const unpin = useMutation({
    mutationFn: (id: number) => apiDelete(`/api/v1/saved-reports/${id}/overview-pin`),
    onSuccess: async () => {
      await qc.invalidateQueries({ queryKey: ['saved-reports'] });
    },
  });
  const briefQ = useQuery({
    queryKey: briefSignalsQueryKey(accountsChoice),
    queryFn: ({ signal }) => apiGet<BriefSignalsResponse>('/api/v1/brief/signals', { signal }),
    staleTime: 30_000,
  });
  // The editor's identity-scoped list: an edit there (e.g. deleting a widget) refreshes this view too.
  const { query: dashQ } = useDashboardList();
  const catalogQ = useQuery({
    queryKey: ['semantics-catalog'],
    queryFn: ({ signal }) => apiGet<CatalogResponse>('/api/v1/semantics/catalog', { signal }),
    staleTime: 60_000,
  });
  // A v2 widget stays a skeleton until the card is given the v2 catalog (undefined = loading, null = none).
  const catalogV2Q = useQuery({
    queryKey: ['semantics-v2-catalog'],
    queryFn: ({ signal }) => fetchCatalogV2(signal),
    retry: false,
    staleTime: 5 * 60_000,
  });
  const reportsQ = useQuery({
    queryKey: ['saved-reports'],
    queryFn: ({ signal }) => apiGet<{ items: SavedReportItem[]; count: number }>('/api/v1/saved-reports', { signal }),
    retry: false,
  });
  const gridQ = useQuery({
    queryKey: homeGridQueryKey(me),
    queryFn: ({ signal }) => apiGet<HomeGridResponse>(HOME_GRID_URL, { signal }),
    enabled: Boolean(me?.id),
    retry: false,
    staleTime: 60_000,
  });

  const brief = ready ? briefQ.data : undefined;
  const dashboards = ready ? dashQ.data?.items ?? [] : [];
  const reports = ready ? reportsQ.data?.items ?? [] : [];
  const metrics = catalogQ.data?.metrics ?? [];
  const signals = brief?.signals ?? [];
  const homeId = useHomeDashboardId();
  const { active } = pickHome(dashboards, homeId);
  const { targets, grid } = useMemo(() => splitHome(active?.widgets ?? []), [active?.widgets]);
  const tiles = useMemo(() => homeTiles(grid), [grid]);
  const byKey = useMemo(() => new Map(tiles.map((t) => [t.key, t])), [tiles]);
  const saved = useMemo(() => savedFor(gridQ.data?.value, active?.id), [gridQ.data, active?.id]);
  const shown = useMemo(() => effectiveLayout(tiles, saved, signals.length), [tiles, saved, signals.length]);
  // A widget added while editing has no box in the draft yet: it takes the one the saved layout gives it.
  const layout = useMemo(() => (editing && draft ? { ...shown, ...draft } : shown), [editing, draft, shown]);
  const canEdit = ready && !isPhone && Boolean(active) && !gridQ.isError;

  const saveGrid = useMutation({
    mutationFn: async (next: HomeLayout | null) => {
      if (!active) throw new Error('There is no home dashboard to arrange.');
      // Only the person's own UI layout is written: never the dashboard's widget layout_json (the job default's start).
      const doc = withDashboard(gridQ.data?.value, active.id, next);
      const res = await apiPut<HomeGridResponse>(HOME_GRID_URL, { value: doc });
      qc.setQueryData(homeGridQueryKey(me), res);
      return res;
    },
  });

  const awaitingBrief = !ready || briefQ.isLoading;
  const briefUnavailable = !awaitingBrief && Boolean(briefQ.isError);
  const catalogV2 = catalogV2Q.isLoading ? undefined : catalogV2Q.isError ? null : catalogV2Q.data ?? null;

  const widgetCard = (w: DashboardWidget, opts: { presentation?: 'card' | 'tile' } = {}) => (
    <DashboardWidgetCard
      widget={w}
      metric={metrics.find((m) => m.key === w.metric_key)}
      catalog={catalogV2}
      ctx={NO_FILTERS}
      dashboardName={active?.name}
      onEdit={() => router.push('/dashboards')}
      onDelete={() => router.push('/dashboards')}
      onPromote={() => router.push('/dashboards')}
      dragHandle={editing}
      centerBody
      presentation={opts.presentation}
    />
  );

  const renderTile = (t: HomeTile): ReactNode => {
    if (t.widget) return widgetCard(t.widget);
    const body =
      t.kind === 'attention' ? (
        <NeedsAttentionTile signals={signals} loading={awaitingBrief} unavailable={briefUnavailable} />
      ) : t.kind === 'stock' ? (
        ready ? <StockHealthPanel /> : null
      ) : (
        <PinnedReportsTile reports={reports} unavailable={Boolean(reportsQ.isError)} onUnpin={(id) => unpin.mutate(id)} />
      );
    return (
      <HomeTileFrame tileKey={t.key} label={BUILT_IN_LABEL[t.key] ?? t.key} editing={editing}>
        {body}
      </HomeTileFrame>
    );
  };

  const startEditing = () => {
    saveGrid.reset();
    setDraft(shown);
    setEditing(true);
  };
  const done = () => {
    const next = draft ?? shown;
    saveGrid.mutate(next, {
      onSuccess: () => {
        setEditing(false);
        setDraft(null);
      },
    });
  };
  const resetToJobDefault = () => {
    saveGrid.mutate(null, { onSuccess: () => setDraft(defaultLayout(tiles, signals.length)) });
  };

  const asOf = brief?.as_of ? brief.as_of.slice(0, 10) : null;
  const headerLine = (
    <Box component="span" sx={{ fontSize: 12, color: 'text.secondary' }} data-testid="overview-header-line">
      {NO_FILTERS.filterCaption}
      {ready && me ? (
        <>
          {' · '}
          <MyAccountsScopeInline />
        </>
      ) : null}
      {asOf ? ` · data as of ${asOf}` : ''}
    </Box>
  );

  const controls = (
    <Stack
      direction={{ xs: 'column', sm: 'row' }}
      justifyContent="space-between"
      alignItems={{ xs: 'stretch', sm: 'center' }}
      spacing={1}
      useFlexGap
      flexWrap="wrap"
      data-testid="overview-controls"
    >
      <Stack direction="row" spacing={1} alignItems="center" useFlexGap flexWrap="wrap">
        {ready ? <JobDefaultSelect /> : null}
        {ready ? <HomeDashboardSelect dashboards={dashboards.map((d) => ({ id: d.id, name: d.name }))} activeId={active?.id} /> : null}
      </Stack>
      <Stack direction="row" spacing={1} alignItems="center" useFlexGap flexWrap="wrap">
        {editing ? (
          <>
            <Button size="small" variant="text" onClick={() => setDraft(tidyLayout(tiles, signals.length))} data-testid="overview-tidy-up">
              Tidy up
            </Button>
            <Button size="small" variant="text" onClick={resetToJobDefault} disabled={saveGrid.isPending} data-testid="overview-reset-layout">
              Reset to job default
            </Button>
          </>
        ) : null}
        {canEdit ? (
          editing ? (
            <Button size="small" variant="contained" onClick={done} disabled={saveGrid.isPending} data-testid="overview-done-editing">
              Done editing
            </Button>
          ) : (
            <Button size="small" variant="outlined" onClick={startEditing} data-testid="overview-edit-layout">
              Edit layout
            </Button>
          )
        ) : null}
        <Button size="small" variant="outlined" component={NextLink} href="/dashboards" startIcon={<AddIcon fontSize="small" />} data-testid="overview-add-tile">
          Add tile
        </Button>
      </Stack>
    </Stack>
  );

  const targetRow = ready ? (
    <Box
      data-testid="overview-target-row"
      sx={{ display: 'grid', gap: 1.5, gridTemplateColumns: { xs: 'minmax(0, 1fr)', md: 'repeat(3, minmax(0, 1fr))' }, alignItems: 'stretch' }}
    >
      {targets.map((w) => (
        <Box key={w.id} sx={{ minWidth: 0, minHeight: 132 }}>
          {widgetCard(w, { presentation: 'tile' })}
        </Box>
      ))}
      {targets.length < 3 ? <AddTargetTile /> : null}
    </Box>
  ) : null;

  const noDashboard = ready && !dashQ.isError && (!active || (active.widgets ?? []).length === 0) ? (
    <PanelRow
      severity="neutral"
      primary="Open Chart builder"
      secondary={!active ? 'No dashboard yet. This home does not invent fixture KPIs.' : `${active.name} has no widgets yet.`}
      href="/dashboards"
    />
  ) : null;

  const gridZone = (
    <Box data-testid="dashboard-zone" data-editing={editing ? 'true' : 'false'}>
      {dashQ.isError ? (
        <Typography color="text.secondary" variant="body2" sx={{ mb: 1 }}>
          Dashboards are not available right now. The editor at /dashboards is still reachable.
        </Typography>
      ) : null}
      {isPhone ? (
        <Stack spacing={1.5} data-testid="dashboard-widget-grid" data-layout="stack">
          {stackOrder(tiles, layout).map((t) => (
            <Box key={t.key} sx={{ minWidth: 0, height: t.widget ? overviewCardHeight(layout[t.key]?.h) : 'auto' }}>
              {renderTile(t)}
            </Box>
          ))}
        </Stack>
      ) : (
        <Box data-testid="dashboard-widget-grid" data-layout="grid" sx={{ mx: '-8px' }}>
          <LayoutGrid
            items={tiles.map((t) => ({ key: t.key, box: layout[t.key] }))}
            editable={editing}
            keyOf={tileKeyOf}
            onChange={(next) => setDraft((d) => ({ ...(d ?? shown), ...Object.fromEntries(next.map((n) => [n.key, n.box])) }))}
            render={(key) => {
              const t = byKey.get(key);
              return t ? renderTile(t) : null;
            }}
          />
        </Box>
      )}
    </Box>
  );

  return (
    <Box data-testid="overview-surface">
      <DomainHeader title="Dashboard" meta={headerLine} />
      <Stack spacing={2}>
        {controls}
        {saveGrid.isError ? (
          <Alert severity="error" variant="outlined" data-testid="overview-layout-error">
            Your layout was not saved: {safeDisplayError(saveGrid.error)}
          </Alert>
        ) : null}
        {editing ? (
          <Typography variant="caption" color="text.secondary" data-testid="overview-editing-hint">
            Drag a tile by its grip or resize it from its corner; arrow keys on a grip move it, Shift and arrows resize it. Done saves this layout for you only.
          </Typography>
        ) : null}
        {targetRow}
        {noDashboard}
        {gridZone}
        <StartWorkPanel />
      </Stack>
    </Box>
  );
}
