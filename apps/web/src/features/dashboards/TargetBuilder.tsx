'use client';

import {
  Alert,
  Box,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  MenuItem,
  Stack,
  TextField,
  Typography,
} from '@mui/material';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import Link from 'next/link';
import { useMemo, useState } from 'react';

import { formatNumber } from '@/features/workbench-ui/charts';
import { HeadlineFigure } from '@/features/workbench-ui/HeadlineFigure';
import { HOME_LAYOUT_URL, pickHome, type HomeLayoutDoc } from '@/features/overview/homeDashboard';
import { apiGet, safeDisplayError } from '@/lib/api';

import { createWidgetV2, fetchCatalogV2, isMissingRouteError } from './builder/api';
import { isPickableGoverned } from './builder/catalog';
import type { CompareMode } from './builder/types';
import { useDashboardList } from './dashboardList';
import { AT_RISK_PERCENTS, prepareTarget, type TargetDraft } from './targetDraft';

const COMPARE_LABEL: Record<CompareMode, string> = {
  none: 'No previous comparison',
  previous_period: 'Previous period, same length',
  previous_year: 'Same dates last year',
};

function emptyDraft(): TargetDraft {
  return {
    title: '',
    measureId: '',
    direction: 'at_least',
    value: '',
    from: '',
    to: '',
    marginPercent: AT_RISK_PERCENTS[0],
    compare: false,
  };
}

export function TargetBuilder() {
  const qc = useQueryClient();
  const { queryKey: listKey, query: listQ } = useDashboardList();
  const catalogQ = useQuery({
    queryKey: ['semantics-v2-catalog'],
    queryFn: ({ signal }) => fetchCatalogV2(signal),
  });
  const homeQ = useQuery({
    queryKey: ['me', 'ui-layout', 'dashboard.home'],
    queryFn: async ({ signal }) => {
      try {
        return await apiGet<HomeLayoutDoc>(HOME_LAYOUT_URL, { signal });
      } catch (error) {
        if (isMissingRouteError(error)) return null;
        throw error;
      }
    },
  });
  const [draft, setDraft] = useState<TargetDraft>(emptyDraft);
  const [savedOpen, setSavedOpen] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);

  const measures = useMemo(
    () => (catalogQ.data?.measures ?? []).filter((measure) => !measure.hidden && (measure.kind !== 'governed' || isPickableGoverned(measure))),
    [catalogQ.data],
  );
  const measure = measures.find((item) => item.id === draft.measureId);
  const unit = measure?.unit ? measure.unit.replaceAll('_', ' ') : null;
  const prepared = prepareTarget(draft, unit, (n) => formatNumber(n, { digits: Number.isInteger(n) ? 0 : 1 }));
  const dashboards = listQ.data?.items ?? [];
  const home = pickHome(dashboards, homeQ.data?.value?.dashboard_id ?? null);
  const dashboard = home.active;
  const compareMode: CompareMode = dashboard?.filters_json?.compare === 'previous_year' || dashboard?.filters_json?.compare === 'previous_period'
    ? dashboard.filters_json.compare
    : 'none';

  const save = useMutation({
    mutationFn: async () => {
      if (!dashboard) throw new Error('You do not have a dashboard yet.');
      if (!prepared.ok) throw new Error(prepared.error);
      const bottom = Math.max(0, ...(dashboard.widgets ?? []).map((widget) => (widget.layout_json?.y ?? 0) + (widget.layout_json?.h ?? 8)));
      return createWidgetV2(dashboard.id, {
        title: draft.title.trim(),
        visual: 'kpi',
        definition_v2: prepared.definition,
        layout_json: { x: 0, y: bottom, w: 6, h: 8 },
      });
    },
    onSuccess: async () => {
      setSaveError(null);
      setSavedOpen(true);
      await qc.invalidateQueries({ queryKey: listKey });
    },
    onError: (error) => setSaveError(safeDisplayError(error)),
  });

  function setMeasure(measureId: string) {
    const next = measures.find((item) => item.id === measureId);
    setDraft((current) => ({
      ...current,
      measureId,
      title: !current.title.trim() || current.title === measure?.label ? next?.label ?? current.title : current.title,
    }));
  }

  return (
    <Stack spacing={2} data-testid="target-builder">
      <Stack direction={{ xs: 'column', md: 'row' }} spacing={2} alignItems="flex-start">
        <Box sx={{ flex: 1, minWidth: 0, width: '100%' }}>
          <Stack spacing={2} component="form" onSubmit={(event) => { event.preventDefault(); if (prepared.ok && dashboard) save.mutate(); }}>
            <Typography variant="panelTitle" component="h2">Choose what to measure</Typography>
            <TextField
              label="Tile title"
              value={draft.title}
              onChange={(event) => setDraft({ ...draft, title: event.target.value })}
              required
              inputProps={{ maxLength: 100 }}
              data-testid="target-title"
            />
            <TextField
              select
              label="Measure"
              value={draft.measureId}
              onChange={(event) => setMeasure(event.target.value)}
              helperText={measure ? 'From the measure catalog' : 'Choose a measure from the catalog'}
              data-testid="target-measure"
              disabled={catalogQ.isLoading || measures.length === 0}
            >
              {measures.map((item) => (
                <MenuItem key={item.id} value={item.id}>{item.label}</MenuItem>
              ))}
            </TextField>
            <Typography variant="caption" color="text.secondary">
              Always limited to the accounts you can see on this dashboard.
            </Typography>

            <Typography variant="panelTitle" component="h2">Set a target and period</Typography>
            <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}>
              <TextField
                select
                label="A good result is"
                value={draft.direction}
                onChange={(event) => setDraft({ ...draft, direction: event.target.value as TargetDraft['direction'] })}
                fullWidth
                data-testid="target-direction"
              >
                <MenuItem value="at_least">At least the target</MenuItem>
                <MenuItem value="at_most">At most the target</MenuItem>
              </TextField>
              <TextField
                label="Target value"
                type="number"
                value={draft.value}
                onChange={(event) => setDraft({ ...draft, value: event.target.value })}
                required
                fullWidth
                helperText={unit ?? 'The catalog gives this measure no unit'}
                data-testid="target-value"
              />
            </Stack>
            <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}>
              <TextField label="Period starts" type="date" value={draft.from} onChange={(event) => setDraft({ ...draft, from: event.target.value })} required fullWidth InputLabelProps={{ shrink: true }} data-testid="target-from" />
              <TextField label="Period ends" type="date" value={draft.to} onChange={(event) => setDraft({ ...draft, to: event.target.value })} required fullWidth InputLabelProps={{ shrink: true }} data-testid="target-to" />
            </Stack>
            <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}>
              <TextField
                select
                label="Compare actual with"
                value={draft.compare ? 'dashboard' : 'none'}
                onChange={(event) => setDraft({ ...draft, compare: event.target.value === 'dashboard' })}
                fullWidth
                helperText={compareMode === 'none' ? 'This dashboard has no comparison set.' : COMPARE_LABEL[compareMode]}
                data-testid="target-compare"
              >
                <MenuItem value="none">No previous comparison</MenuItem>
                {compareMode === 'none' ? null : (
                  <MenuItem value="dashboard">{COMPARE_LABEL[compareMode]}</MenuItem>
                )}
              </TextField>
              <TextField
                select
                label="At-risk margin"
                value={String(draft.marginPercent)}
                onChange={(event) => setDraft({ ...draft, marginPercent: Number(event.target.value) as TargetDraft['marginPercent'] })}
                fullWidth
                data-testid="target-margin"
              >
                {AT_RISK_PERCENTS.map((percent) => (
                  <MenuItem key={percent} value={String(percent)}>
                    {percent === 0 ? 'No at-risk band' : `Within ${percent}% of target`}
                  </MenuItem>
                ))}
              </TextField>
            </Stack>
            {!prepared.ok ? <Typography color="error" variant="caption" role="status">{prepared.error}</Typography> : null}
            {catalogQ.isError ? <Alert severity="error">{safeDisplayError(catalogQ.error)}</Alert> : null}
            {listQ.isError ? <Alert severity="error">{safeDisplayError(listQ.error)}</Alert> : null}
            {catalogQ.isSuccess && !catalogQ.data ? (
              <Alert severity="info">The measure catalog is not available. A target needs a measure from that catalog.</Alert>
            ) : null}
            {catalogQ.isSuccess && catalogQ.data && measures.length === 0 ? (
              <Alert severity="info">The catalog has no measures you can target.</Alert>
            ) : null}
            {listQ.isSuccess && dashboards.length === 0 ? (
              <Alert severity="info">
                You do not have a dashboard yet. <Link href="/dashboards">Open Chart builder</Link> and add one, then set a target.
              </Alert>
            ) : null}
            {saveError ? <Alert severity="error">{saveError}</Alert> : null}
            <Stack direction="row" spacing={1} alignItems="center">
              <Typography variant="caption" color="text.secondary" sx={{ flex: 1 }}>
                Only your dashboard changes. Your role default stays available.
              </Typography>
              <Button type="submit" variant="contained" disabled={!prepared.ok || !dashboard || save.isPending} data-testid="target-save">
                Add tile to my Dashboard
              </Button>
            </Stack>
          </Stack>
        </Box>

        <Stack spacing={2} sx={{ width: { xs: '100%', md: 360 }, flexShrink: 0 }}>
          <Typography variant="panelTitle" component="h2">Your tile</Typography>
          <Typography variant="caption" color="text.secondary">The actual figure is calculated on your dashboard.</Typography>
          <HeadlineFigure
            lead
            label={draft.title.trim() || 'Your target'}
            value="—"
            unit={unit ?? undefined}
            state="empty"
            stateNote={prepared.ok ? 'Your target is defined. Open the dashboard to see the actual.' : 'Complete the fields to define a target.'}
            testId="target-preview"
          />
          <Box>
            <Typography variant="subtitle2" component="h3">How to read this target</Typography>
            {prepared.ok ? (
              <Stack spacing={0.5} sx={{ mt: 1 }}>
                <Typography variant="caption">Measure: {measure?.label ?? draft.measureId}</Typography>
                <Typography variant="caption">Period: {draft.from} – {draft.to}</Typography>
                <Typography variant="caption">On track: {prepared.bands.good}</Typography>
                <Typography variant="caption">At risk: {prepared.bands.risk}</Typography>
                <Typography variant="caption">Behind: {prepared.bands.behind}</Typography>
              </Stack>
            ) : (
              <Typography variant="caption" color="text.secondary" display="block" sx={{ mt: 1 }}>{prepared.error}</Typography>
            )}
          </Box>
        </Stack>
      </Stack>

      <Dialog open={savedOpen} onClose={() => setSavedOpen(false)} data-testid="target-saved">
        <DialogTitle>Tile added</DialogTitle>
        <DialogContent>
          <Typography variant="body2">The tile is on your dashboard. This page does not invent the actual figure.</Typography>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setSavedOpen(false)}>Keep reviewing</Button>
          <Button component={Link} href="/dashboards" variant="contained">Open dashboard</Button>
        </DialogActions>
      </Dialog>
    </Stack>
  );
}
