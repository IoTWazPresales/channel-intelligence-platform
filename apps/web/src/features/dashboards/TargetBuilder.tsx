'use client';

import {
  Alert,
  Box,
  Paper,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  InputAdornment,
  MenuItem,
  Stack,
  TextField,
  Typography,
} from '@mui/material';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import Link from 'next/link';
import { useEffect, useMemo, useState } from 'react';

import { formatChartValue, formatNumber } from '@/features/workbench-ui/charts';
import { HeadlineFigure } from '@/features/workbench-ui/HeadlineFigure';
import { TenantConfigNotice, userFacingError } from '@/features/workbench-ui/TenantConfigNotice';
import { HOME_LAYOUT_URL, pickHome, type HomeLayoutDoc } from '@/features/overview/homeDashboard';
import { useCurrentUser } from '@/features/shell/useCurrentUser';
import { apiGet, apiPost, safeDisplayError } from '@/lib/api';
import { myAccountsFilterOn, setMyAccountsChoice } from '@/lib/myAccounts';
import { useMyAccountsChoice } from '@/lib/useMyAccountsCleared';

import { createWidgetV2, fetchCatalogV2, isMissingRouteError } from './builder/api';
import { isPickableGoverned, isRatio, measureUnit, modelOf } from './builder/catalog';
import { compareModeLabel, compareWindow, kpiDelta } from './builder/dates';
import { periodRows } from './builder/shape';
import { targetLine, targetProgress, TARGET_STATUS_LABEL } from './builder/targets';
import { targetFieldSx } from './targetFieldSx';
import type { CompareMode } from './builder/types';
import { useDashboardList } from './dashboardList';
import { AT_RISK_PERCENTS, prepareTarget, type TargetDraft } from './targetDraft';
import { measureTotal, refusalText, useTargetFacts } from './targetPreview';
import { calendarWasSaved, periodContaining, type CalendarPreview } from './tenantPeriod';

const COMPARE_OPTIONS: { id: CompareMode; label: string }[] = [
  { id: 'previous_period', label: 'Previous period, same length' },
  { id: 'previous_year', label: 'Same dates last year' },
  { id: 'none', label: 'No previous comparison' },
];

type ProfilePeriod = {
  overrides_present?: string[];
  business_calendar?: Record<string, unknown>;
  reporting_today?: string | null;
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
    compare: 'previous_period',
  };
}

function SectionHead({ n, title }: { n: string; title: string }) {
  return (
    <Stack direction="row" spacing={1} alignItems="center">
      <Box
        component="span"
        aria-hidden
        sx={{ display: 'grid', placeItems: 'center', width: 23, height: 23, border: 1, borderColor: 'divider', borderRadius: '7px', color: 'primary.main', fontSize: 10, fontWeight: 700 }}
      >
        {n}
      </Box>
      <Typography variant="panelTitle" component="h2">{title}</Typography>
    </Stack>
  );
}

export function TargetBuilder() {
  const qc = useQueryClient();
  const { data: me } = useCurrentUser();
  const accountsChoice = useMyAccountsChoice();
  const filterOn = myAccountsFilterOn(me, accountsChoice);
  const assigned = me?.my_accounts?.assigned_count ?? 0;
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
  const profileQ = useQuery({
    queryKey: ['auth', 'tenant-commercial-profile'],
    queryFn: ({ signal }) => apiGet<ProfilePeriod>('/api/v1/auth/tenant-commercial-profile', { signal }),
  });
  const calendarSaved = calendarWasSaved(profileQ.data);
  const previewQ = useQuery({
    queryKey: ['business-calendar-preview', 'targets', profileQ.data?.business_calendar],
    enabled: calendarSaved && Boolean(profileQ.data?.business_calendar),
    queryFn: ({ signal }) =>
      apiPost<CalendarPreview>(
        '/api/v1/auth/business-calendar/preview',
        { business_calendar: profileQ.data?.business_calendar },
        { signal },
      ),
  });
  const [draft, setDraft] = useState<TargetDraft>(emptyDraft);
  const [datesTouched, setDatesTouched] = useState(false);
  const [savedOpen, setSavedOpen] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);

  useEffect(() => {
    if (datesTouched) return;
    const period = periodContaining(previewQ.data);
    if (!period) return;
    setDraft((current) => (current.from || current.to ? current : { ...current, from: period.from, to: period.to }));
  }, [datesTouched, previewQ.data]);

  const measures = useMemo(
    () => (catalogQ.data?.measures ?? []).filter((measure) => !measure.hidden && (measure.kind !== 'governed' || isPickableGoverned(measure))),
    [catalogQ.data],
  );
  const measure = measures.find((item) => item.id === draft.measureId);
  const unit = measure?.unit ? measure.unit.replaceAll('_', ' ') : null;
  const chartUnit = measureUnit(measure);
  const source = modelOf(catalogQ.data, measure?.model)?.label;
  const prepared = prepareTarget(draft, unit, (n) => formatNumber(n, { digits: Number.isInteger(n) ? 0 : 1 }));
  const dashboards = listQ.data?.items ?? [];
  const home = pickHome(dashboards, homeQ.data?.value?.dashboard_id ?? null);
  const dashboard = home.active;
  const accountsKey = `${accountsChoice ?? 'default'}:${filterOn ? 'on' : 'off'}`;
  const reportedDay = profileQ.data?.reporting_today;
  const asOf = profileQ.isSuccess
    ? reportedDay && /^\d{4}-\d{2}-\d{2}$/.test(reportedDay) ? reportedDay : null
    : profileQ.isError
      ? null
      : undefined;
  const facts = useTargetFacts(prepared.ok ? prepared.definition : null, catalogQ.data, measure, accountsKey, asOf);
  const actualResp = facts.actualQ.isPlaceholderData ? undefined : facts.actualQ.data;
  const compareResp = facts.compareQ.isPlaceholderData ? undefined : facts.compareQ.data;
  const sparkResp = facts.sparkQ.isPlaceholderData ? undefined : facts.sparkQ.data;
  const actual = measureTotal(actualResp, draft.measureId);
  const previous = measureTotal(compareResp, draft.measureId);
  const actualRefusal = refusalText(actualResp);
  const compareRefusal = refusalText(compareResp);
  const progress = prepared.ok ? targetProgress(actual, prepared.definition.display?.target) : null;
  const delta = draft.compare === 'none' ? null : kpiDelta(actual, previous, { ratio: isRatio(measure) });
  const sparkValues = sparkResp?.ok
    ? periodRows(sparkResp, [draft.measureId]).map((row) => (typeof row[draft.measureId] === 'number' ? (row[draft.measureId] as number) : 0))
    : [];
  const previousWindow = prepared.ok && draft.compare !== 'none'
    ? compareWindow({ from: draft.from, to: draft.to }, draft.compare)
    : null;
  const comparisonName = compareModeLabel(draft.compare);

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

  function setScope(value: string) {
    setMyAccountsChoice(value === 'assigned' ? 'on' : 'off');
  }

  const waitingForDay = asOf === undefined;
  const loadingActual = waitingForDay || facts.actualQ.isPlaceholderData || Boolean(facts.actualQ.isFetching && !actualResp);
  const actualFailed = facts.actualQ.isError && !facts.actualQ.isPlaceholderData;
  const blocked = facts.plan?.status === 'blocked' ? facts.plan.message : null;
  const figureState = !prepared.ok || blocked ? 'empty' : loadingActual ? 'loading' : actual == null ? 'empty' : 'ready';
  const figureNote = !prepared.ok
    ? prepared.error
    : blocked
      ? blocked
      : actualFailed
        ? userFacingError(facts.actualQ.error)
        : loadingActual
          ? 'Loading the actual to date.'
          : actualRefusal
            ? actualRefusal
            : profileQ.isError
              ? userFacingError(profileQ.error)
              : asOf === null
                ? 'The reporting day is not available.'
                : actual == null
                  ? 'No actual for this period.'
                  : undefined;
  const comparisonFoot = draft.compare === 'none'
    ? ' No previous comparison.'
    : facts.compareQ.isPlaceholderData || (facts.compareQ.isFetching && !compareResp)
      ? ' Loading the earlier figure.'
      : facts.compareQ.isError
        ? ` ${userFacingError(facts.compareQ.error)}`
        : compareRefusal
          ? ` ${compareRefusal}`
          : previous == null
            ? ' No earlier figure for that comparison.'
            : previousWindow && comparisonName
              ? ` ${comparisonName[0].toUpperCase()}${comparisonName.slice(1)}: ${previousWindow.from} – ${previousWindow.to}.`
              : '';

  return (
    <Stack spacing={2} data-testid="target-builder">
      <Stack direction={{ xs: 'column', md: 'row' }} spacing={2} alignItems="flex-start">
        <Paper elevation={0} sx={{ flex: 1, minWidth: 0, width: '100%', p: 2.5 }} data-testid="target-form-panel">
          <Stack spacing={2} component="form" onSubmit={(event) => { event.preventDefault(); if (prepared.ok && dashboard) save.mutate(); }}>
            <SectionHead n="01" title="Choose what to measure" />
            <TextField
                sx={targetFieldSx}
              label="Tile title"
              value={draft.title}
              onChange={(event) => setDraft({ ...draft, title: event.target.value })}
              required
              inputProps={{ maxLength: 100 }}
              data-testid="target-title"
            />
            <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}>
              <TextField
                sx={targetFieldSx}
                select
                label="Measure"
                value={draft.measureId}
                onChange={(event) => setMeasure(event.target.value)}
                helperText={measure ? (source ? `From ${source}` : 'From the measure catalog') : 'Choose a measure from the catalog'}
                data-testid="target-measure"
                disabled={catalogQ.isLoading || measures.length === 0}
                fullWidth
              >
                {measures.map((item) => (
                  <MenuItem key={item.id} value={item.id}>{item.label}</MenuItem>
                ))}
              </TextField>
              <TextField
                sx={targetFieldSx}
                select
                label="Account scope"
                value={filterOn ? 'assigned' : 'permitted'}
                onChange={(event) => setScope(event.target.value)}
                helperText={assigned === 0
                  ? 'No accounts are assigned, so this shows the wider book your role and product lines allow.'
                  : 'Always limited to your access. My accounts applies for this sign-in.'}
                data-testid="target-scope"
                fullWidth
              >
                <MenuItem value="permitted">All permitted accounts</MenuItem>
                <MenuItem value="assigned" disabled={assigned === 0}>My assigned accounts</MenuItem>
              </TextField>
            </Stack>

            <SectionHead n="02" title="Set a target and period" />
            <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}>
              <TextField
                sx={targetFieldSx}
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
                sx={targetFieldSx}
                label="Target value"
                type="number"
                value={draft.value}
                onChange={(event) => setDraft({ ...draft, value: event.target.value })}
                required
                fullWidth
                inputProps={{ step: 'any' }}
                data-testid="target-value"
                InputProps={unit ? { endAdornment: <InputAdornment position="end">{unit}</InputAdornment> } : undefined}
              />
            </Stack>
            <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}>
              <TextField
                sx={targetFieldSx}
                label="Period starts"
                type="date"
                value={draft.from}
                onChange={(event) => { setDatesTouched(true); setDraft({ ...draft, from: event.target.value }); }}
                required
                fullWidth
                InputLabelProps={{ shrink: true }}
                data-testid="target-from"
              />
              <TextField
                sx={targetFieldSx}
                label="Period ends"
                type="date"
                value={draft.to}
                onChange={(event) => { setDatesTouched(true); setDraft({ ...draft, to: event.target.value }); }}
                required
                fullWidth
                InputLabelProps={{ shrink: true }}
                data-testid="target-to"
              />
            </Stack>
            <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}>
              <TextField
                sx={targetFieldSx}
                select
                label="Compare actual with"
                value={draft.compare}
                onChange={(event) => setDraft({ ...draft, compare: event.target.value as CompareMode })}
                fullWidth
                data-testid="target-compare"
              >
                {COMPARE_OPTIONS.map((option) => (
                  <MenuItem key={option.id} value={option.id}>{option.label}</MenuItem>
                ))}
              </TextField>
              <TextField
                sx={targetFieldSx}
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
            <Alert severity="info">This target covers the whole period. The preview shows the actual to date from your facts.</Alert>
            {profileQ.isSuccess && !calendarSaved ? <TenantConfigNotice codes={['business_calendar_not_configured']} /> : null}
            {previewQ.data?.configured_for_day === false ? <TenantConfigNotice codes={['business_calendar_day_not_covered']} /> : null}
            {!prepared.ok ? <Typography color="error" variant="caption" role="status">{prepared.error}</Typography> : null}
            {catalogQ.isError ? <Alert severity="error">{safeDisplayError(catalogQ.error)}</Alert> : null}
            {listQ.isError ? <Alert severity="error">{safeDisplayError(listQ.error)}</Alert> : null}
            {profileQ.isError ? <Alert severity="error">{safeDisplayError(profileQ.error)}</Alert> : null}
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
                Only your Dashboard changes. Your role default stays available.
              </Typography>
              <Button type="submit" variant="contained" disabled={!prepared.ok || !dashboard || save.isPending} data-testid="target-save">
                Add tile to my Dashboard
              </Button>
            </Stack>
          </Stack>
        </Paper>

        <Stack spacing={2} sx={{ width: { xs: '100%', md: 360 }, flexShrink: 0 }} data-testid="target-preview-column">
          <SectionHead n="03" title="Check the tile" />
          <Stack direction="row" justifyContent="space-between" alignItems="baseline">
            <Typography variant="panelTitle" component="h2">Your tile</Typography>
            <Typography variant="caption" color="text.secondary">Updates as you edit</Typography>
          </Stack>
          <HeadlineFigure
            presentation="target"
            statusLabel={progress ? TARGET_STATUS_LABEL[progress.status] : undefined}
            label={draft.title.trim() || 'Your target'}
            value={formatChartValue(actual, chartUnit, 'full')}
            severity={progress?.status === 'on_track' ? 'good' : progress?.status === 'at_risk' ? 'warn' : progress?.status === 'behind' ? 'bad' : 'neutral'}
            state={figureState}
            stateNote={figureNote}
            target={progress && prepared.ok ? targetLine(progress, prepared.definition.display!.target!, (n) => formatChartValue(n, chartUnit, 'full')) : undefined}
            progress={progress?.attainment != null ? { value: progress.attainment, label: `${Math.round(progress.attainment * 100)}% of target` } : undefined}
            delta={delta ? { ...delta, goodWhen: draft.direction === 'at_most' ? 'down' : 'up', period: compareModeLabel(draft.compare) } : undefined}
            sparkline={sparkValues.length > 1 ? { values: sparkValues, label: 'Actual across the period' } : undefined}
            caption={draft.from && draft.to ? `${draft.from} – ${draft.to}${filterOn ? ' · My assigned accounts' : ' · All permitted accounts'}` : undefined}
            testId="target-preview"
          />
          <Box>
            <Typography variant="subtitle2" component="h3">How to read this target</Typography>
            <Stack spacing={0.5} sx={{ mt: 1 }}>
              {measure ? <Typography variant="caption">Measure: {measure.label}</Typography> : null}
              {source ? <Typography variant="caption">From {source}</Typography> : null}
              {prepared.ok ? (
                <>
                  <Typography variant="caption">Period: {draft.from} – {draft.to}</Typography>
                  <Typography variant="caption">On track: {prepared.bands.good}</Typography>
                  <Typography variant="caption">At risk: {prepared.bands.risk}</Typography>
                  <Typography variant="caption">Behind: {prepared.bands.behind}</Typography>
                </>
              ) : (
                <Typography variant="caption" color="text.secondary">{prepared.error}</Typography>
              )}
            </Stack>
          </Box>
          <Typography variant="caption" color="text.secondary">
            Targets and layout belong to you.
            {comparisonFoot}
          </Typography>
        </Stack>
      </Stack>

      <Dialog open={savedOpen} onClose={() => setSavedOpen(false)} data-testid="target-saved">
        <DialogTitle>Tile added</DialogTitle>
        <DialogContent>
          <Typography variant="body2">The tile is on your dashboard. Open it to see this target with the rest of your layout.</Typography>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setSavedOpen(false)}>Keep reviewing</Button>
          <Button component={Link} href="/brief" variant="contained">Open dashboard</Button>
        </DialogActions>
      </Dialog>
    </Stack>
  );
}
