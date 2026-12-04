'use client';

import { Box, LinearProgress, Paper, Skeleton, Stack, Typography } from '@mui/material';
import { alpha, lighten, useTheme, type Theme } from '@mui/material/styles';
import type { KeyboardEvent, ReactNode } from 'react';

import { Sparkline, visuallyHiddenSx, type ChartTone } from './charts';

export type Severity = 'neutral' | 'good' | 'warn' | 'bad';

/**
 * How the tile is laid out. `standard` is the headline strip tile every existing caller gets.
 * `tile` is the dashboard target tile: a tone bar across the top, value with its unit, a trend at the
 * top right, status beside the delta and a progress rail along the bottom. `target` is the target
 * builder's preview: title and period, the value beside a ring of attainment, a full-width trend.
 * Both read their colours from the theme, so light and dark follow the theme and nothing is a literal.
 */
export type FigurePresentation = 'standard' | 'tile' | 'target';

const TONE_CHART: Record<Severity, ChartTone> = { neutral: 'primary', good: 'success', warn: 'warning', bad: 'danger' };

function toneOf(theme: Theme, severity: Severity) {
  const main =
    severity === 'bad'
      ? theme.palette.error.main
      : severity === 'warn'
        ? theme.palette.warning.main
        : severity === 'good'
          ? theme.palette.success.main
          : theme.palette.primary.main;
  // Text in a status colour needs the lighter ink on a dark surface; on paper the colour itself reads.
  const ink = theme.palette.mode === 'dark' ? lighten(main, 0.55) : main;
  return { main, ink };
}

function AttainmentRing({ value, tone, label }: { value: number | null; tone: string; label: string }) {
  const radius = 43;
  const circumference = 2 * Math.PI * radius;
  const shown = value == null ? 0 : Math.max(0, Math.min(1, value));
  return (
    <Box component="svg" viewBox="0 0 104 104" role="img" aria-label={label} sx={{ width: 104, height: 104, overflow: 'visible' }} data-testid="figure-target-ring">
      <circle cx="52" cy="52" r={radius} fill="none" strokeWidth="7" style={{ stroke: 'currentColor', opacity: 0.18 }} />
      <circle
        cx="52"
        cy="52"
        r={radius}
        fill="none"
        stroke={tone}
        strokeWidth="7"
        strokeLinecap="round"
        strokeDasharray={circumference}
        strokeDashoffset={circumference * (1 - shown)}
        transform="rotate(-90 52 52)"
      />
      <text x="52" y="51" textAnchor="middle" style={{ font: 'inherit', fontSize: 16, fontWeight: 600, fill: 'currentColor', fontVariantNumeric: 'tabular-nums' }}>
        {value == null ? '—' : `${Math.round(value * 1000) / 10}%`}
      </text>
      <text x="52" y="65" textAnchor="middle" style={{ font: 'inherit', fontSize: 9, fill: 'currentColor', opacity: 0.8 }}>
        of target
      </text>
    </Box>
  );
}

/** Data state of a tile. `ready` is the default; the others replace or annotate the value. */
export type FigureState = 'ready' | 'loading' | 'empty' | 'stale';

/**
 * The one KPI tile: legible numerals (28px), tabular figures, severity in two
 * channels (colour + glyph/caption), optional delta and click-through. Used for domain headline
 * strips and the dashboard `kpi` widget body.
 *
 * N-0109 (mockup-report-system): optional `target`, `delta.period`, `sparkline`, `lead` (larger
 * value) and `state` (loading / empty / stale with `stateNote`). All optional; existing callers
 * render exactly as before.
 */
export function HeadlineFigure({
  label,
  value,
  unit,
  delta,
  caption,
  severity = 'neutral',
  onClick,
  compact = false,
  fitBox = false,
  dense = false,
  target,
  progress,
  sparkline,
  state = 'ready',
  stateNote,
  lead = false,
  presentation = 'standard',
  statusLabel,
  embedded = false,
  labelHidden = false,
  testId,
}: {
  label: string;
  value: ReactNode;
  unit?: string;
  delta?: {
    text: string;
    direction: 'up' | 'down' | 'flat';
    /** Which direction is good. `neutral` colours the delta as secondary text. Default `up`. */
    goodWhen?: 'up' | 'down' | 'neutral';
    /** Comparison period, e.g. "W38" → "▼ 0.6w vs W38". */
    period?: string;
  };
  caption?: string;
  severity?: Severity;
  onClick?: () => void;
  compact?: boolean;
  /**
   * Size the figure to the box it sits in (a dashboard widget): the number follows the box height. Only for a
   * parent with a definite height: a size container ignores its content, so in an auto-height strip it collapses.
   */
  fitBox?: boolean;
  dense?: boolean;
  /** Plain target line beside the delta, e.g. "target ≥ 4 weeks". */
  target?: string;
  /** Narrow target-progress rail under the value (0..1 is clamped); label is the accessible description. */
  progress?: { value: number; label: string };
  /** Trend under the value; `label` is the accessible description. */
  sparkline?: { values: number[]; label: string };
  state?: FigureState;
  /** Why the tile is empty or stale, in plain words ("No plan lines in P09."). */
  stateNote?: string;
  /** Lead tile in a strip: larger value. */
  lead?: boolean;
  /** See `FigurePresentation`. Only a ready tile uses `tile` or `target`; loading, empty and stale keep the standard tile. */
  presentation?: FigurePresentation;
  /** Status in words ("Behind"), shown with a dot in the status colour by `tile` and `target`. */
  statusLabel?: string;
  /**
   * Inside a widget card (approved chart board, D11): one surface. The figure draws no box of its own (no fill, border,
   * padding, status strip or edge) and its label is sentence case; the card is the frame.
   */
  embedded?: boolean;
  /** The label repeats the card title above it: kept for assistive technology, not drawn (board D2: one heading). */
  labelHidden?: boolean;
  testId?: string;
}) {
  const theme = useTheme();
  const surface = embedded
    ? ({ bgcolor: 'transparent', border: 0, borderLeft: 0, boxShadow: 'none', backgroundImage: 'none', borderRadius: 0, p: 0, '&::before': { display: 'none' } } as const)
    : {};
  if (presentation !== 'standard' && state === 'ready') {
    const { main: toneMain, ink: toneInk } = toneOf(theme, severity);
    const deltaGoodHere =
      delta && delta.direction !== 'flat' && delta.goodWhen !== 'neutral' ? (delta.goodWhen ?? 'up') === delta.direction : undefined;
    const deltaInk =
      deltaGoodHere === undefined ? theme.palette.text.secondary : deltaGoodHere ? toneOf(theme, 'good').ink : toneOf(theme, 'bad').ink;
    const arrowGlyph = delta?.direction === 'up' ? '↑' : delta?.direction === 'down' ? '↓' : '■';
    const deltaText = delta ? `${arrowGlyph} ${delta.text}${delta.period ? ` vs ${delta.period}` : ''}` : null;
    const sparkValues = sparkline && sparkline.values.length > 1 ? sparkline : null;
    const status = statusLabel ? (
      <Typography component="span" sx={{ fontSize: 12, fontWeight: 650, color: toneInk, whiteSpace: 'nowrap' }} data-testid="figure-status">
        ● {statusLabel}
      </Typography>
    ) : null;
    const rail = progress ? (
      <LinearProgress
        variant="determinate"
        value={Math.max(0, Math.min(1, progress.value)) * 100}
        aria-label={progress.label}
        sx={{ mt: 1.1, height: 4, borderRadius: 2, bgcolor: 'action.hover', '& .MuiLinearProgress-bar': { bgcolor: toneMain, borderRadius: 2 } }}
        data-testid="figure-target-progress"
      />
    ) : null;
    const frame = {
      position: 'relative',
      overflow: 'hidden',
      height: '100%',
      cursor: onClick ? 'pointer' : 'default',
      '&::before': { content: '""', position: 'absolute', top: 0, left: 0, right: 0, height: 3, bgcolor: toneMain },
      '&:focus-visible': { outline: `2px solid ${theme.palette.primary.main}`, outlineOffset: 2 },
    } as const;
    const interactive = {
      onClick,
      role: onClick ? 'button' : undefined,
      tabIndex: onClick ? 0 : undefined,
      onKeyDown: onClick ? (e: KeyboardEvent) => (e.key === 'Enter' || e.key === ' ') && onClick() : undefined,
    };

    if (presentation === 'target') {
      return (
        <Paper
          elevation={0}
          {...interactive}
          data-testid={testId}
          data-state={state}
          data-presentation="target"
          sx={{ ...frame, p: 2.5, backgroundImage: `linear-gradient(125deg, ${alpha(theme.palette.primary.main, 0.15)}, transparent 80%)`, ...surface }}
        >
          <Typography component="h3" sx={labelHidden ? visuallyHiddenSx : { fontSize: 14, fontWeight: 600, pr: 2 }} data-testid={testId ? `${testId}-label` : undefined}>
            {label}
          </Typography>
          {caption ? (
            <Typography sx={{ fontSize: 10, color: 'text.secondary', mt: 0.5 }} data-testid="figure-caption">
              {caption}
            </Typography>
          ) : null}
          <Box sx={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) 104px', gap: 0.6, alignItems: 'center', mt: 2.5, mb: 1.5 }}>
            <Box>
              <Typography sx={{ fontSize: 35, lineHeight: 1.1, fontWeight: 650, letterSpacing: '-1.1px', fontVariantNumeric: 'tabular-nums' }}>{value}</Typography>
              {unit ? <Typography sx={{ fontSize: 11, color: 'text.secondary', mt: 0.4 }}>{unit}</Typography> : null}
            </Box>
            {progress ? <AttainmentRing value={progress.value} tone={toneMain} label={progress.label} /> : null}
          </Box>
          {status}
          {target ? (
            <Typography sx={{ fontSize: 11, color: 'text.secondary', mt: 0.75, fontVariantNumeric: 'tabular-nums' }}>{target}</Typography>
          ) : null}
          {sparkValues ? <Sparkline values={sparkValues.values} label={sparkValues.label} tone={TONE_CHART.neutral} height={57} /> : null}
          {deltaText ? (
            <Box sx={{ mt: 1.25, pt: 1.25, borderTop: 1, borderColor: 'divider', fontSize: 10, color: deltaInk, fontVariantNumeric: 'tabular-nums' }}>
              {deltaText}
            </Box>
          ) : null}
        </Paper>
      );
    }

    return (
      <Paper
        elevation={0}
        {...interactive}
        data-testid={testId}
        data-state={state}
        data-presentation="tile"
        sx={{
          ...frame,
          p: '13px 15px 12px',
          containerType: 'inline-size',
          backgroundImage: lead ? `linear-gradient(125deg, ${alpha(theme.palette.primary.main, 0.15)}, transparent 70%)` : undefined,
          ...surface,
        }}
      >
        <Typography component="h3" sx={labelHidden ? visuallyHiddenSx : { fontSize: 12, fontWeight: 600 }} data-testid={testId ? `${testId}-label` : undefined}>
          {label}
        </Typography>
        <Stack direction="row" alignItems="baseline" spacing={0.9} sx={{ mt: 1.25 }}>
          <Typography component="span" sx={{ fontSize: 33, lineHeight: 1, fontWeight: 650, letterSpacing: '-1.2px', fontVariantNumeric: 'tabular-nums' }}>
            {value}
          </Typography>
          {unit ? (
            <Typography component="span" sx={{ fontSize: 11, color: 'text.secondary' }}>
              {unit}
            </Typography>
          ) : null}
        </Stack>
        {sparkValues ? (
          <Box sx={{ position: 'absolute', top: 38, right: 14, width: 88, '@container (max-width: 240px)': { display: 'none' } }}>
            <Sparkline values={sparkValues.values} label={sparkValues.label} tone={TONE_CHART[severity]} height={34} />
          </Box>
        ) : null}
        {target ? (
          <Typography sx={{ fontSize: 11, color: 'text.secondary', mt: 0.6, fontVariantNumeric: 'tabular-nums' }}>{target}</Typography>
        ) : null}
        {caption ? (
          <Typography sx={{ fontSize: 11, color: 'text.secondary', mt: 0.6, lineHeight: 1.3 }} data-testid="figure-caption">
            {caption}
          </Typography>
        ) : null}
        {status || deltaText ? (
          <Stack direction="row" justifyContent="space-between" alignItems="center" spacing={1} sx={{ mt: 1.25, fontSize: 11 }}>
            {status ?? <span />}
            {deltaText ? <Box component="span" sx={{ color: deltaInk, fontVariantNumeric: 'tabular-nums' }}>{deltaText}</Box> : null}
          </Stack>
        ) : null}
        {rail}
      </Paper>
    );
  }
  const sevColor =
    severity === 'bad'
      ? theme.palette.error.main
      : severity === 'warn'
        ? theme.palette.warning.main
        : severity === 'good'
          ? theme.palette.success.main
          : theme.palette.text.primary;
  const deltaGood =
    delta && delta.direction !== 'flat' && delta.goodWhen !== 'neutral'
      ? (delta.goodWhen ?? 'up') === delta.direction
      : undefined;
  const deltaColor =
    deltaGood === undefined ? theme.palette.text.secondary : deltaGood ? theme.palette.success.main : theme.palette.error.main;
  const arrow = delta?.direction === 'up' ? '▲' : delta?.direction === 'down' ? '▼' : '■';
  const loading = state === 'loading';
  const empty = state === 'empty';
  const stale = state === 'stale';
  const valueSize = dense ? 20 : compact ? 24 : lead ? 33 : 28;
  const showValueRow = !loading;
  const showDeltaRow = !loading && !empty && (delta || caption || target);

  return (
    <Paper
      elevation={0}
      onClick={onClick}
      role={onClick ? 'button' : undefined}
      tabIndex={onClick ? 0 : undefined}
      onKeyDown={onClick ? (e) => (e.key === 'Enter' || e.key === ' ') && onClick() : undefined}
      aria-busy={loading ? true : undefined}
      data-testid={testId}
      data-state={state}
      sx={{
        p: dense ? 1.25 : compact ? 1.5 : 2,
        height: '100%',
        containerType: fitBox ? 'size' : undefined,
        cursor: onClick ? 'pointer' : 'default',
        borderLeft: severity !== 'neutral' ? `3px solid ${sevColor}` : undefined,
        transition: 'border-color 120ms',
        '&:hover': onClick ? { borderColor: 'primary.main' } : undefined,
        '&:focus-visible': { outline: `2px solid ${theme.palette.primary.main}`, outlineOffset: 2 },
        ...surface,
      }}
    >
      <Typography
        variant="caption"
        sx={
          labelHidden
            ? visuallyHiddenSx
            : embedded
            ? { display: 'block', fontSize: 12, fontWeight: 600, color: 'text.secondary' }
            : { display: 'block', textTransform: 'uppercase', letterSpacing: '0.06em', fontSize: 11 }
        }
        data-testid={testId ? `${testId}-label` : undefined}
      >
        {label}
      </Typography>
      {loading ? (
        <>
          <Skeleton variant="rounded" width="60%" height={valueSize + 4} sx={{ mt: 0.5 }} />
          <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 0.5 }}>
            {stateNote ?? 'Loading…'}
          </Typography>
        </>
      ) : null}
      {showValueRow ? (
        <Stack direction="row" alignItems="baseline" spacing={0.75} sx={{ mt: 0.25 }}>
          <Typography
            component="span"
            sx={{
              fontSize: fitBox ? 'clamp(22px, 22cqh, 64px)' : valueSize,
              letterSpacing: '-1.2px',
              lineHeight: 1,
              fontWeight: 650,
              fontVariantNumeric: 'tabular-nums',
              color: empty ? 'text.secondary' : severity === 'neutral' ? 'text.primary' : sevColor,
            }}
          >
            {empty ? '—' : value}
          </Typography>
          {unit && !empty ? (
            <Typography component="span" variant="caption" color="text.secondary">
              {unit}
            </Typography>
          ) : null}
        </Stack>
      ) : null}
      {progress && !loading && !empty ? (
        <LinearProgress
          variant="determinate"
          value={Math.max(0, Math.min(1, progress.value)) * 100}
          aria-label={progress.label}
          color={severity === 'bad' ? 'error' : severity === 'warn' ? 'warning' : severity === 'good' ? 'success' : 'primary'}
          sx={{ mt: 0.75, height: 4, borderRadius: 2 }}
          data-testid="figure-target-progress"
        />
      ) : null}
      {empty && stateNote ? (
        <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 0.5, lineHeight: 1.35 }} data-testid="figure-empty-note">
          {stateNote}
        </Typography>
      ) : null}
      {showDeltaRow ? (
        <Box sx={{ mt: 0.5, display: 'flex', gap: 1, alignItems: 'flex-start', flexWrap: 'wrap', minHeight: 18 }}>
          {delta ? (
            <Typography variant="caption" sx={{ color: deltaColor, fontVariantNumeric: 'tabular-nums' }}>
              {arrow} {delta.text}
              {delta.period ? ` vs ${delta.period}` : ''}
            </Typography>
          ) : null}
          {target ? (
            <Typography variant="caption" color="text.secondary" sx={{ fontVariantNumeric: 'tabular-nums' }}>
              {target}
            </Typography>
          ) : null}
          {caption ? (
            <Typography
              variant="caption"
              color="text.secondary"
              sx={{ display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical', overflow: 'hidden', lineHeight: 1.3 }}
            >
              {caption}
            </Typography>
          ) : null}
        </Box>
      ) : null}
      {stale ? (
        <Typography
          variant="caption"
          sx={{ display: 'block', mt: 0.5, color: theme.palette.warning.main, lineHeight: 1.35 }}
          data-testid="figure-stale-note"
        >
          ◷ {stateNote ?? 'This figure may be out of date.'}
        </Typography>
      ) : null}
      {sparkline && !loading && !empty && sparkline.values.length > 1 ? (
        <Sparkline values={sparkline.values} label={sparkline.label} tone={severity === 'bad' ? 'danger' : severity === 'warn' ? 'warning' : 'primary'} />
      ) : null}
    </Paper>
  );
}

/**
 * Responsive strip of headline figures; wraps to 2-up at 390px. Strips wider than three
 * columns split in half at md so a two-line DualMoney figure is not clipped at ~1024px,
 * and only reach the full column count at lg.
 */
export function HeadlineStrip({ children, columns }: { children: ReactNode; columns?: number }) {
  const full = columns ? `repeat(${columns}, minmax(0, 1fr))` : 'repeat(auto-fit, minmax(180px, 1fr))';
  const mid = columns && columns > 3 ? `repeat(${Math.ceil(columns / 2)}, minmax(0, 1fr))` : full;
  return (
    <Box
      sx={{
        display: 'grid',
        gap: 1.5,
        gridTemplateColumns: {
          xs: 'repeat(2, minmax(0, 1fr))',
          md: mid,
          lg: full,
        },
      }}
    >
      {children}
    </Box>
  );
}
