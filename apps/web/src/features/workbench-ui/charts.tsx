'use client';

import { Box, ButtonBase, Stack, Typography, useMediaQuery } from '@mui/material';
import { alpha, useTheme } from '@mui/material/styles';
import { useEffect, useId, useState, type MouseEvent as ReactMouseEvent, type ReactNode } from 'react';
import {
  Area,
  Bar,
  BarChart,
  CartesianGrid,
  ComposedChart,
  LabelList,
  Line,
  Pie,
  PieChart,
  ReferenceLine,
  ResponsiveContainer,
  Scatter,
  ScatterChart,
  Tooltip,
  XAxis,
  YAxis,
  Cell,
} from 'recharts';

import { currencyNarrowSymbol, moneyFormat } from '@/features/settings/moneyFormat';
import { CONTROLS_MIN_ROWS, ChartControls, useChartControls, type ChartControlsProp, type ChartControlsState } from './ChartControls';
import { applyTopN, sortRows, topNCaption, type RowSort, type TopN } from './chartRows';

/**
 * Shared Recharts primitives with theme-bound axes/tooltips.
 * Ported from design-lab/primitives/charts.tsx so production containers inherit the same grammar.
 *
 * N-0109 adds what reports need: number/unit formatting helpers, threshold state, `RankedBars`
 * (horizontal, sorted, direct-labelled, threshold line, state colour from theme tokens),
 * `Sparkline`, an opt-in last-point label on `TrendChart`, and `ChartFigure` (accessible name +
 * visually-hidden data table). Existing exports keep their defaults.
 *
 * N-0114 (chart fixes): `unit` drives ticks, labels, tooltips and the hidden table
 * (`formatChartValue`); axis titles (`xAxisTitle` = the category or time axis, `yAxisTitle` = the
 * value axis, whatever the orientation) render as HTML captions so they wrap at 390 px; an HTML
 * legend (`ChartLegend`) whenever there is more than one series; long names wrap or angle and keep
 * the full name on hover and in the tooltip; category charts go horizontal when labels are long or
 * many; the chart toolbar (`ChartControls`) sets top N and sort; `ShareChart` draws pies and donuts.
 * Only formatting and layout change: every number is the caller's.
 *
 * N-0116 (click to filter): optional click callbacks hand back the clicked datum and the mouse event
 * (so Ctrl/Cmd-click can add): `onRowClick` on `CategoryBars` and `RankedBars`, `onPointClick` and
 * `onSeriesClick` on `TrendChart`, `onSliceClick` on `ShareChart`. Legend items become buttons when
 * clickable, so the same filter is reachable by keyboard (Enter or Space).
 */

/** Mouse event handed to a chart click callback (Ctrl/Cmd adds to a selection). */
export type ChartClickEvent = ReactMouseEvent | MouseEvent | undefined;

/* ------------------------------------------------------------------------------------------------
 * Number and unit formatting
 * ---------------------------------------------------------------------------------------------- */

export type MeasureUnit = 'zar' | 'weeks' | 'units' | 'percent' | 'usd' | 'count' | 'days' | 'quarters' | 'number';

/** No-break space: groups ("1 092") and the compact suffix ("1.2 M") never wrap apart. */
const GROUP = ' ';

/**
 * Locale-stable grouping: "1 092", "5.4". `en-ZA` in ICU uses a decimal comma, which would turn
 * 4.37 into "4,37"; reports use a decimal point and a space for thousands (same as the lab).
 */
export function formatNumber(v: number | null | undefined, opts: { digits?: number; minDigits?: number } = {}): string {
  if (v == null || !Number.isFinite(v)) return '—';
  const digits = opts.digits ?? 2;
  const s = v.toLocaleString('en-US', {
    maximumFractionDigits: digits,
    minimumFractionDigits: opts.minDigits ?? 0,
  });
  return s.replace(/,/g, GROUP);
}

/**
 * Chart series are denominated in ZAR or USD. The glyph comes from the tenant locale.
 * With no locale, the ISO code is shown so a symbol is not invented.
 */
function measureSymbol(unit: 'zar' | 'usd'): string {
  const code = unit === 'zar' ? 'ZAR' : 'USD';
  const locale = moneyFormat().locale;
  if (!locale) return code;
  try {
    return currencyNarrowSymbol(code, locale);
  } catch {
    return code;
  }
}

/** Plain unit word for a measure; used in column headers ("Cover (weeks)") and KPI tiles. */
export function unitWord(unit: MeasureUnit): string | null {
  switch (unit) {
    case 'zar':
      return measureSymbol('zar');
    case 'weeks':
      return 'weeks';
    case 'units':
      return 'units';
    case 'percent':
      return '%';
    case 'usd':
      return measureSymbol('usd');
    case 'days':
      return 'days';
    case 'quarters':
      return 'quarters';
    case 'count':
    case 'number':
    default:
      return null;
  }
}

/**
 * Format a governed value by unit. `style: 'bare'` returns the number only (for tiles whose unit
 * sits beside the value); `'short'` uses compact suffixes for chart labels ("5.4w").
 */
export function formatMeasure(
  v: number | null | undefined,
  unit: MeasureUnit,
  style: 'bare' | 'short' | 'long' = 'bare',
): string {
  if (v == null || !Number.isFinite(v)) return '—';
  switch (unit) {
    case 'weeks': {
      const n = formatNumber(v, { digits: 1, minDigits: 1 });
      return style === 'short' ? `${n}w` : style === 'long' ? `${n} weeks` : n;
    }
    case 'percent': {
      // Governed rates are ratios (0.86 → 86.0%).
      return `${formatNumber(v * 100, { digits: 1, minDigits: 1 })}%`;
    }
    case 'usd':
    case 'zar': {
      const n = formatNumber(v, { digits: Math.abs(v) < 100 ? 2 : 0 });
      return style === 'bare' ? n : `${measureSymbol(unit)}${GROUP}${n}`;
    }
    case 'units':
    case 'count': {
      const n = formatNumber(v, { digits: Number.isInteger(v) ? 0 : 1 });
      return style === 'long' && unit === 'units' ? `${n} units` : n;
    }
    case 'days': {
      const n = formatNumber(v, { digits: 0 });
      return style === 'short' ? `${n}d` : style === 'long' ? `${n} days` : n;
    }
    case 'quarters': {
      const n = formatNumber(v, { digits: 1 });
      return style === 'short' ? `${n}q` : style === 'long' ? `${n} quarters` : n;
    }
    case 'number':
    default:
      return formatNumber(v, { digits: 2 });
  }
}

export type ChartValueStyle = 'tick' | 'label' | 'full';

/** One band for a whole axis, so 7 000 and 14 k are not mixed on the same scale. The 100 k band also keeps one precision ("50 k", "100 k", not "50.0 k", "100 k"). */
function axisBand(maxAbs: number): number {
  if (maxAbs >= 1e9) return 1e9;
  if (maxAbs >= 1e6) return 1e6;
  if (maxAbs >= 100_000) return 100_000;
  if (maxAbs >= 10_000) return 10_000;
  return 0;
}

/** Compact magnitude (no sign): full grouping under 10 000, then k (1 decimal under 100 k), M, bn. `band` forces that scale for every tick. */
function compactMagnitude(a: number, band = 0): string {
  const scale = Math.max(a, band);
  if (scale < 10_000) return formatNumber(a, { digits: a < 10 ? 2 : a < 100 ? 1 : 0 });
  if (scale < 1e6) {
    const digits = scale < 1e5 ? 1 : 0;
    const k = Number((a / 1e3).toFixed(digits));
    // 999 999 rounds to "1 000 k": say "1 M" instead.
    if (k < 1000) return `${formatNumber(k, { digits, ...(band ? { minDigits: digits } : {}) })}${GROUP}k`;
  }
  if (scale < 1e9) {
    const m = Number((a / 1e6).toFixed(1));
    if (m < 1000) return `${formatNumber(m, { digits: 1, ...(band >= 1e6 ? { minDigits: 1 } : {}) })}${GROUP}M`;
  }
  return `${formatNumber(a / 1e9, { digits: 1, ...(band >= 1e9 ? { minDigits: 1 } : {}) })}${GROUP}bn`;
}

/**
 * Chart text for a value by unit (N-0114). `tick` is compact for axes, `label` for bar ends and the
 * last point, `full` for tooltips and the hidden data table. Decimal point, space for thousands
 * ("1.2 M", "1 234 567"). A zar or usd series takes its symbol from the tenant locale when one
 * is set, otherwise the ISO code. The sign goes before the symbol. Percent takes ratios.
 * Formatting only: the value itself is never rounded upstream of the text.
 */
export function formatChartValue(v: number | null | undefined, unit: MeasureUnit = 'number', style: ChartValueStyle = 'full', band = 0): string {
  if (v == null || !Number.isFinite(v)) return '—';
  const sign = v < 0 ? '-' : '';
  const a = Math.abs(v);
  switch (unit) {
    case 'zar':
    case 'usd': {
      const symbol = measureSymbol(unit);
      if (style !== 'full') return `${sign}${symbol}${GROUP}${compactMagnitude(a, band)}`;
      const d = a < 100 ? 2 : 0;
      return `${sign}${symbol}${GROUP}${formatNumber(a, { digits: d, minDigits: d })}`;
    }
    case 'units':
      return style === 'full' ? `${formatNumber(v, { digits: Number.isInteger(v) ? 0 : 1 })} units` : `${sign}${compactMagnitude(a, band)}`;
    case 'count':
      return style === 'full' ? formatNumber(v, { digits: Number.isInteger(v) ? 0 : 1 }) : `${sign}${compactMagnitude(a, band)}`;
    case 'percent': {
      // Ticks drop the decimal unless the tick sits between whole points (a step under 1 pp).
      const p = v * 100;
      return style === 'tick' ? `${formatNumber(p, { digits: 1 })}%` : `${formatNumber(p, { digits: 1, minDigits: 1 })}%`;
    }
    case 'weeks': {
      if (style === 'tick') return formatNumber(v, { digits: 1 });
      const n = formatNumber(v, { digits: 1, minDigits: 1 });
      return style === 'label' ? `${n}w` : `${n} weeks`;
    }
    case 'days': {
      const n = formatNumber(v, { digits: 0 });
      return style === 'tick' ? n : style === 'label' ? `${n}d` : `${n} days`;
    }
    case 'quarters': {
      const n = formatNumber(v, { digits: 1 });
      return style === 'tick' ? n : style === 'label' ? `${n}q` : `${n} quarters`;
    }
    case 'number':
    default:
      return style === 'full' ? formatNumber(v, { digits: 2 }) : `${sign}${compactMagnitude(a, band)}`;
  }
}

/* ------------------------------------------------------------------------------------------------
 * Value and time axes (approved chart board, 3 Dec 2026: D4, D5)
 * ---------------------------------------------------------------------------------------------- */

/** A round step (1, 2, 2.5 or 5 × 10ⁿ) so `intervals` steps reach `max`. */
function niceStep(max: number, intervals: number): number {
  const raw = max / intervals;
  const mag = 10 ** Math.floor(Math.log10(raw));
  return ([1, 2, 2.5, 5, 10].find((m) => m * mag >= raw - 1e-12) ?? 10) * mag;
}

/** Value axis: four ticks from 0 at a round step, the top at or above `max` (0, 500, 1k, 1.5k). */
export function valueAxisTicks(max: number): number[] {
  if (!Number.isFinite(max) || max <= 0) return [0, 1, 2, 3];
  const step = niceStep(max, 3);
  return [0, 1, 2, 3].map((i) => Math.round(i * step * 1e6) / 1e6);
}

/** A number in the tenant's number locale (decimal point and grouping), at most `digits` decimals. */
function localeNumber(v: number, digits: number): string {
  const locale = moneyFormat().locale;
  if (!locale) return formatNumber(v, { digits });
  try {
    return new Intl.NumberFormat(locale, { maximumFractionDigits: digits }).format(v);
  } catch {
    return formatNumber(v, { digits });
  }
}

/**
 * Compact value-axis label: 0, 500, 1k, 1.5k, 10k, 1.2M, in the tenant number locale. Zero is always "0" (never
 * "0.0 k"); decimals only when the value has them. Units without a magnitude (percent, weeks, days, quarters) keep
 * their own tick text.
 */
export function compactTick(v: number, unit: MeasureUnit = 'number'): string {
  if (!Number.isFinite(v)) return '';
  if (unit === 'percent' || unit === 'weeks' || unit === 'days' || unit === 'quarters') return formatChartValue(v, unit, 'tick');
  const sign = v < 0 ? '-' : '';
  const a = Math.abs(v);
  let text: string;
  if (a === 0) text = '0';
  else if (a < 1000) text = localeNumber(a, a < 10 ? 2 : a < 100 ? 1 : 0);
  else if (a < 999_950) text = `${localeNumber(a / 1e3, 1)}k`;
  else if (a < 999_950_000) text = `${localeNumber(a / 1e6, 1)}M`;
  else text = `${localeNumber(a / 1e9, 1)}bn`;
  if (unit === 'zar' || unit === 'usd') return a === 0 ? '0' : `${sign}${measureSymbol(unit)}${GROUP}${text}`;
  return `${sign}${text}`;
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

/**
 * First day of the period a time-axis label names: an ISO week ("2026-W30", Monday), a day ("2026-07-20"), a month
 * ("2026-07") or a quarter ("2026-Q3"). Null for anything else (a category name).
 */
export function periodStartOf(label: unknown): Date | null {
  const s = String(label ?? '').trim();
  let m = /^(\d{4})-W(\d{1,2})$/i.exec(s);
  if (m) {
    const year = Number(m[1]);
    const week = Number(m[2]);
    if (week < 1 || week > 53) return null;
    const jan4 = Date.UTC(year, 0, 4);
    const jan4Day = (new Date(jan4).getUTCDay() + 6) % 7;
    return new Date(jan4 - jan4Day * 86_400_000 + (week - 1) * 7 * 86_400_000);
  }
  m = /^(\d{4})-(\d{2})-(\d{2})/.exec(s);
  if (m) return new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3])));
  m = /^(\d{4})-(\d{2})$/.exec(s);
  if (m) return new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, 1));
  m = /^(\d{4})-?Q([1-4])$/i.exec(s);
  if (m) return new Date(Date.UTC(Number(m[1]), (Number(m[2]) - 1) * 3, 1));
  return null;
}

/**
 * Month ticks for a time axis: the first point of each month, at most `maxTicks` (every k-th month when there are
 * more), labelled "Jul" when every point falls in one calendar year, otherwise "Jul 2026". Null when a label is not a
 * period (the caller keeps its own ticks). Week codes never reach the axis; the tooltip still shows them.
 */
export function monthTicks(
  labels: unknown[],
  maxTicks = 6,
  /** Each label's first day when the rows carry it (`bucket_start`), e.g. for fiscal-calendar labels. */
  starts?: unknown[],
): { ticks: unknown[]; label: (v: unknown) => string } | null {
  if (labels.length < 2) return null;
  // Quarters keep their own label ("2026-Q3" reads better than the month it starts in).
  if (labels.some((l) => /Q[1-4]$/i.test(String(l ?? '').trim()))) return null;
  const dates = (starts && starts.length === labels.length ? starts : labels).map(periodStartOf);
  if (dates.some((d) => d == null)) return null;
  const firsts: { value: unknown; month: number; year: number; index: number }[] = [];
  let last = '';
  labels.forEach((value, i) => {
    const d = dates[i]!;
    const key = `${d.getUTCFullYear()}-${d.getUTCMonth()}`;
    if (key !== last) firsts.push({ value, month: d.getUTCMonth(), year: d.getUTCFullYear(), index: i });
    last = key;
  });
  if (firsts.length < 2) {
    // One month: day ticks ("20 Jul"), still at most `maxTicks`.
    const step = Math.max(1, Math.ceil(labels.length / maxTicks));
    const picked = labels.filter((_, i) => i % step === 0);
    const text = new Map(labels.map((v, i) => [String(v), `${dates[i]!.getUTCDate()} ${MONTHS[dates[i]!.getUTCMonth()]}`]));
    return { ticks: picked, label: (v) => text.get(String(v)) ?? '' };
  }
  // A window that opens on a month's last days ("31 Aug, 7 Sep, ...") would put two labels side by side: drop the first.
  const minGap = Math.max(2, Math.ceil(labels.length / (2 * maxTicks)));
  if (firsts.length > 2 && firsts[1].index - firsts[0].index < minGap) firsts.shift();
  const every = Math.max(1, Math.ceil(firsts.length / maxTicks));
  const kept = firsts.filter((_, i) => i % every === 0);
  const oneYear = dates[0]!.getUTCFullYear() === dates[dates.length - 1]!.getUTCFullYear();
  const byValue = new Map(kept.map((f) => [String(f.value), oneYear ? MONTHS[f.month] : `${MONTHS[f.month]} ${f.year}`]));
  return { ticks: kept.map((f) => f.value), label: (v) => byValue.get(String(v)) ?? '' };
}

/**
 * Props for a value axis that starts at 0: four round ticks, the domain ending on the top tick, compact labels.
 * Null when values go below zero (the axis keeps Recharts' own ticks) so negative bars are never clipped.
 */
function zeroValueAxis(maxValue: number, minValue: number, unit: MeasureUnit | undefined, format?: (v: number) => string) {
  if (!(minValue >= 0)) return null;
  const ticks = valueAxisTicks(maxValue);
  return {
    ticks,
    domain: [0, ticks[ticks.length - 1]] as [number, number],
    tickFormatter: format ?? ((v: number) => compactTick(v, unit ?? 'number')),
    interval: 0 as const,
    allowDataOverflow: false,
  };
}

/** Gridlines on the value axis only: dashed and light (the divider at half strength). */
function gridProps(c: { gridSoft: string }, valueAxis: 'x' | 'y') {
  return { stroke: c.gridSoft, strokeDasharray: '3 3', vertical: valueAxis === 'x', horizontal: valueAxis === 'y' };
}

/**
 * Axis title with its unit: "Sales value (R)", "Fill rate (%)". No bracket when the label already
 * names the unit as a word ("Weeks of cover"), the same rule as report column headers.
 */
export function axisTitle(label: string, unit?: MeasureUnit | null): string {
  const w = unit ? unitWord(unit) : null;
  if (!w) return label;
  const esc = w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  if (new RegExp(`(^|[^a-z])${esc}($|[^a-z])`, 'i').test(label)) return label;
  return `${label} (${w})`;
}

/**
 * Lower-is-worse state against two thresholds (cover-type measures). Warren 2026-10-09:
 * stop (red) under 2 weeks, warn (amber) under 4 weeks, otherwise ok (blue).
 */
export type ThresholdState = 'stop' | 'warn' | 'ok';

export function thresholdState(
  value: number | null | undefined,
  limits: { stop: number; warn: number } = { stop: 2, warn: 4 },
): ThresholdState | null {
  if (value == null || !Number.isFinite(value)) return null;
  if (value < limits.stop) return 'stop';
  if (value < limits.warn) return 'warn';
  return 'ok';
}

type ValueFormatters = { tick: (v: number) => string; label: (v: number) => string; full: (v: number) => string };

/** `unit` drives every text; an explicit `format` / `axisFormat` still overrides (back-compat). */
function chartFormatters(unit?: MeasureUnit, format?: (v: number) => string, axisFormat?: (v: number) => string, axisMax = 0): ValueFormatters {
  const u = unit ?? 'number';
  const band = axisBand(axisMax);
  return {
    tick: axisFormat ?? format ?? ((v) => formatChartValue(v, u, 'tick', band)),
    label: format ?? ((v) => formatChartValue(v, u, 'label')),
    full: format ?? ((v) => formatChartValue(v, u, 'full')),
  };
}

/**
 * Right margin for a horizontal number axis. Recharts centres the last tick on the plot edge, so a label
 * wider than the default margin is cut off ("7 65"); reserve half its estimated width, as timeAxisLayout
 * does for dates. The axis rounds its top tick up, so size from the largest value plus one character.
 */
export function valueAxisRightPad(axisMax: number, tick: (v: number) => string) {
  const chars = tick(axisMax).length + 1;
  return Math.min(48, Math.max(12, Math.ceil(chars * 3.2) + 4));
}

function toNumber(v: unknown): number | null {
  if (v == null || v === '') return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

const cellText = (f: (v: number) => string, v: unknown) => {
  const n = toNumber(v);
  return n == null ? '—' : f(n);
};

/* ------------------------------------------------------------------------------------------------
 * Long category names and layout
 * ---------------------------------------------------------------------------------------------- */

/** Average glyph width at the 11 px axis size; used to estimate label widths without measuring text. */
const CHAR_PX = 6.4;
/** Width assumed before the first measurement (and in jsdom). */
const FALLBACK_WIDTH = 640;

/**
 * Bars run horizontal when there are more than 8 categories or a label over 14 characters.
 * A time axis is never flipped; `force` wins over the rule.
 */
export function chooseCategoryLayout(
  labels: string[],
  opts: { timeAxis?: boolean; force?: 'vertical' | 'horizontal' } = {},
): 'vertical' | 'horizontal' {
  if (opts.force) return opts.force;
  if (opts.timeAxis) return 'vertical';
  const longest = labels.reduce((m, l) => Math.max(m, l.length), 0);
  return labels.length > 8 || longest > 14 ? 'horizontal' : 'vertical';
}

/**
 * Break a label at word boundaries into at most `maxLines` lines; words longer than a line are
 * hard-broken. When text is left over, the last line ends with "…" (the full name stays on hover).
 */
export function wrapLabel(text: string, maxCharsPerLine: number, maxLines = 2): string[] {
  const max = Math.max(1, Math.floor(maxCharsPerLine));
  const words = text.trim().split(/\s+/).filter(Boolean);
  if (!words.length) return [''];
  const lines: string[] = [];
  let cur = '';
  for (let w of words) {
    while (w.length > max) {
      if (cur) {
        lines.push(cur);
        cur = '';
      }
      lines.push(w.slice(0, max));
      w = w.slice(max);
    }
    if (!w) continue;
    if (!cur) cur = w;
    else if (cur.length + 1 + w.length <= max) cur = `${cur} ${w}`;
    else {
      lines.push(cur);
      cur = w;
    }
  }
  if (cur) lines.push(cur);
  if (lines.length <= maxLines) return lines;
  const kept = lines.slice(0, maxLines);
  const last = kept[maxLines - 1];
  kept[maxLines - 1] = `${last.length >= max ? last.slice(0, max - 1) : last}…`;
  return kept;
}

/** Label column for horizontal bars: wide enough for capitals, at least 72 px, at most 45% of the chart. */
export function horizontalLabelWidth(labels: string[], chartWidth: number): number {
  const longest = labels.reduce((m, l) => Math.max(m, l.length), 0);
  return Math.floor(Math.max(72, Math.min(longest * 7.4 + 20, 0.45 * chartWidth)));
}

/** Width of an element, kept current with a ResizeObserver (0 until measured). */
export function useElementWidth<T extends HTMLElement>(): [(el: T | null) => void, number] {
  const [el, setEl] = useState<T | null>(null);
  const [width, setWidth] = useState(0);
  useEffect(() => {
    if (!el) return;
    setWidth(el.getBoundingClientRect().width);
    if (typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver((entries) => {
      const w = entries[0]?.contentRect.width;
      if (w != null) setWidth(w);
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, [el]);
  return [setEl, width];
}

type TickProps = { x?: number | string; y?: number | string; payload?: { value?: unknown } };

/**
 * Category tick: up to two wrapped lines (vertical bars) or a wrapped label column (horizontal
 * bars); one angled line when the band is too narrow. Every tick carries the full name in <title>.
 */
function categoryTick(opts: {
  orientation: 'bottom' | 'left';
  maxChars: number;
  angled?: boolean;
  fill: string;
  fontSize?: number;
  /** Turns the axis value (a category key) into the name drawn. Without it the value itself is drawn. */
  format?: (value: unknown) => string;
}) {
  const fontSize = opts.fontSize ?? 11;
  return function CategoryTick(props: TickProps) {
    const full = opts.format ? opts.format(props.payload?.value) : String(props.payload?.value ?? '');
    const x = Number(props.x);
    const y = Number(props.y);
    if (opts.angled) {
      return (
        <text x={x} y={y} dy={8} textAnchor="end" transform={`rotate(-35, ${x}, ${y})`} fill={opts.fill} fontSize={fontSize} data-testid="chart-category-tick">
          <title>{full}</title>
          {wrapLabel(full, opts.maxChars, 1)[0]}
        </text>
      );
    }
    const lines = wrapLabel(full, opts.maxChars, 2);
    if (opts.orientation === 'left') {
      const first = lines.length > 1 ? -2.5 : 4;
      return (
        <text x={x} y={y} textAnchor="end" fill={opts.fill} fontSize={fontSize} data-testid="chart-category-tick">
          <title>{full}</title>
          {lines.map((l, i) => (
            <tspan key={i} x={x} dy={i === 0 ? first : 13}>
              {l}
            </tspan>
          ))}
        </text>
      );
    }
    return (
      <text x={x} y={y} textAnchor="middle" fill={opts.fill} fontSize={fontSize} data-testid="chart-category-tick">
        <title>{full}</title>
        {lines.map((l, i) => (
          <tspan key={i} x={x} dy={i === 0 ? '0.71em' : 13}>
            {l}
          </tspan>
        ))}
      </text>
    );
  };
}

/** Bottom category axis: band width → characters per line, wrapped line count, axis height. */
function bottomAxisLayout(labels: string[], plotWidth: number) {
  const band = plotWidth / Math.max(1, labels.length);
  // Under 40 px even two lines are unreadable: one angled line instead.
  const angled = band < 40;
  const maxChars = angled ? 18 : Math.max(3, Math.floor(band / CHAR_PX));
  const longest = labels.reduce((m, l) => Math.max(m, l.length), 0);
  const lines = angled ? 1 : Math.max(1, ...labels.map((l) => wrapLabel(l, maxChars).length));
  const height = angled ? Math.round(16 + Math.min(18, longest) * CHAR_PX * 0.574) : Math.max(30, 14 + 13 * lines);
  return { angled, maxChars, height };
}

/**
 * Time (or other single-line) x axis: show every `step`-th label so none touch, and keep half a label
 * of room at the right edge so the last one is never clipped. Recharts' own thinning estimates label
 * width badly for dates ("2026-02-09 2026-02-16" ran together), so the step is computed from the text.
 */
export function timeAxisLayout(labels: string[], plotWidth: number) {
  const longest = labels.reduce((m, l) => Math.max(m, l.length), 0);
  const labelPx = longest * 6.4 + 18;
  const fit = Math.max(1, Math.floor(Math.max(40, plotWidth) / labelPx));
  const step = Math.max(1, Math.ceil(labels.length / fit));
  return { interval: step - 1, rightPad: Math.min(48, Math.ceil(longest * 3.2)) };
}

/** Left label column for horizontal bars: width, characters per line, row height for wrapped labels. */
function leftAxisLayout(labels: string[], chartWidth: number, labelWidth?: number, minRow = 26) {
  const width = labelWidth ?? horizontalLabelWidth(labels, chartWidth);
  const maxChars = Math.max(4, Math.floor((width - 12) / CHAR_PX));
  const lines = Math.max(1, ...labels.map((l) => wrapLabel(l, maxChars).length));
  return { width, maxChars, rowHeight: Math.max(minRow, lines * 14 + 10) };
}

const warnedUntitled = new Set<string>();

/** Development-only nudge: a chart with axes should title both. No effect in production. */
function useUntitledWarning(chart: string, xAxisTitle?: string, yAxisTitle?: string) {
  useEffect(() => {
    if (process.env.NODE_ENV !== 'development' || (xAxisTitle && yAxisTitle) || warnedUntitled.has(chart)) return;
    warnedUntitled.add(chart);
    console.warn(`${chart}: pass xAxisTitle and yAxisTitle (with the unit) so every axis is titled.`);
  }, [chart, xAxisTitle, yAxisTitle]);
}

/* ------------------------------------------------------------------------------------------------
 * Theme
 * ---------------------------------------------------------------------------------------------- */

export type ChartTone = 'primary' | 'secondary' | 'muted' | 'success' | 'warning' | 'danger';

/** Categorical slots in fixed order (validated light/dark pairs, moved from the dashboard widget chart). */
const SERIES_LIGHT = ['#2a78d6', '#9a3412', '#1baf7a', '#92400e', '#e87ba4', '#14532d', '#6250d6', '#991b1b'];
const SERIES_DARK = ['#3987e5', '#fdba74', '#199e70', '#fcd34d', '#d55181', '#86efac', '#9085e9', '#fca5a5'];

function useChartTheme() {
  const theme = useTheme();
  return {
    grid: theme.palette.divider,
    /** Value-axis gridlines: the divider at about half strength, dashed. */
    gridSoft: alpha(theme.palette.divider, 0.5),
    axis: theme.palette.text.secondary,
    primary: theme.palette.primary.main,
    secondary: theme.palette.secondary.main,
    success: theme.palette.success.main,
    warning: theme.palette.warning.main,
    danger: theme.palette.error.main,
    muted: theme.palette.text.disabled,
    text: theme.palette.text.primary,
    paper: theme.palette.background.paper,
    /** Hover band behind the active category; visible in light and dark. */
    cursor: theme.palette.action.hover,
    series: theme.palette.mode === 'dark' ? SERIES_DARK : SERIES_LIGHT,
    tooltip: {
      contentStyle: {
        background: theme.palette.background.default,
        border: `1px solid ${theme.palette.divider}`,
        borderRadius: 8,
        fontSize: 12,
        maxWidth: 280,
        whiteSpace: 'normal' as const,
      },
      labelStyle: { color: theme.palette.text.primary, fontWeight: 600 },
      itemStyle: { color: theme.palette.text.secondary },
      // The full category name: the touch path, since <title> does not show on touch.
      labelFormatter: (label: unknown) => String(label ?? ''),
    },
  };
}

function useChartMotion() {
  const reduce = useMediaQuery('(prefers-reduced-motion: reduce)');
  if (reduce) return { isAnimationActive: false, animationDuration: 0, animationEasing: 'ease-out' as const };
  return { isAnimationActive: true, animationDuration: 800, animationEasing: 'ease-out' as const };
}

function toneColor(c: ReturnType<typeof useChartTheme>, t?: ChartTone): string {
  switch (t) {
    case 'secondary':
      return c.secondary;
    case 'muted':
      return c.muted;
    case 'success':
      return c.success;
    case 'warning':
      return c.warning;
    case 'danger':
      return c.danger;
    case 'primary':
    default:
      return c.primary;
  }
}

/* ------------------------------------------------------------------------------------------------
 * Accessible chart wrapper: an accessible name for the drawing plus a visually-hidden data table.
 * ---------------------------------------------------------------------------------------------- */

export const visuallyHiddenSx = {
  border: 0,
  clip: 'rect(0 0 0 0)',
  height: '1px',
  margin: '-1px',
  overflow: 'hidden',
  padding: 0,
  position: 'absolute',
  whiteSpace: 'nowrap',
  width: '1px',
} as const;

export type ChartDataTable = { caption: string; columns: string[]; rows: string[][] };

export function ChartFigure({
  summary,
  table,
  children,
  testId,
}: {
  /** Accessible name of the drawing: what it shows, in one sentence. */
  summary: string;
  /** The same numbers as a table for screen readers (visually hidden). */
  table?: ChartDataTable;
  children: ReactNode;
  testId?: string;
}) {
  return (
    // overflowX clip: Recharts keeps its hidden tooltip box beside the plot, which must not widen a 390 page.
    <Box component="figure" sx={{ m: 0, position: 'relative', overflowX: 'clip' }} data-testid={testId}>
      <Box role="img" aria-label={summary}>
        {children}
      </Box>
      {table ? (
        // The hidden box is a div: a table ignores width 1px and would widen the page at 390.
        <Box sx={visuallyHiddenSx}>
        <table>
          <caption>{table.caption}</caption>
          <thead>
            <tr>
              {table.columns.map((c, i) => (
                <th key={`${c}-${i}`} scope="col">
                  {c}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {table.rows.map((r, i) => (
              <tr key={i}>
                {r.map((cell, j) =>
                  j === 0 ? (
                    <th key={j} scope="row">
                      {cell}
                    </th>
                  ) : (
                    <td key={j}>{cell}</td>
                  ),
                )}
              </tr>
            ))}
          </tbody>
        </table>
        </Box>
      ) : null}
    </Box>
  );
}

export function ChartFrame({ height = 220, children }: { height?: number; children: React.ReactElement }) {
  return (
    <Box sx={{ width: '100%', height }}>
      <ResponsiveContainer width="100%" height="100%">
        {children}
      </ResponsiveContainer>
    </Box>
  );
}

/** Swatch legend above the plot: full names, wrapping, series colours. */
export function ChartLegend({
  items,
  onItemClick,
}: {
  items: { label: string; color: string; value?: string; share?: string; clickable?: boolean; selected?: boolean; dashed?: boolean }[];
  /** Legend items become buttons (keyboard reachable) when set; `clickable: false` keeps one plain. */
  onItemClick?: (index: number, e: ChartClickEvent) => void;
}) {
  return (
    <Box component="ul" sx={{ display: 'flex', flexWrap: 'wrap', gap: 1.75, rowGap: 0.5, m: 0, mb: 1, p: 0, listStyle: 'none' }} data-testid="chart-legend">
      {items.map((it, i) => {
        const content = (
          <>
            {it.dashed ? (
              <Box component="span" aria-hidden data-legend-dashed sx={{ width: 14, height: 0, borderTop: `2px dashed ${it.color}`, flexShrink: 0 }} />
            ) : (
              <Box component="span" aria-hidden sx={{ width: 10, height: 10, borderRadius: '2px', bgcolor: it.color, flexShrink: 0 }} />
            )}
            <Typography variant="caption" color="text.secondary" sx={{ overflowWrap: 'anywhere', fontWeight: it.selected ? 700 : undefined }}>
              {it.label}
              {it.value || it.share ? ` · ${[it.value, it.share].filter(Boolean).join(' · ')}` : ''}
            </Typography>
          </>
        );
        const clickable = Boolean(onItemClick) && it.clickable !== false;
        return (
          <Box component="li" key={`${it.label}-${i}`} sx={{ display: 'inline-flex', alignItems: 'center', gap: 0.75, minWidth: 0 }}>
            {clickable ? (
              <ButtonBase
                onClick={(e) => onItemClick?.(i, e)}
                aria-pressed={Boolean(it.selected)}
                aria-label={`Filter by ${it.label}`}
                data-testid="chart-legend-item"
                sx={{
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: 0.75,
                  borderRadius: 1,
                  px: 0.25,
                  '&:focus-visible': { outline: '2px solid', outlineColor: 'primary.main', outlineOffset: 1 },
                }}
              >
                {content}
              </ButtonBase>
            ) : (
              content
            )}
          </Box>
        );
      })}
    </Box>
  );
}

/**
 * Axis title. Not drawn (approved chart board, D2: the card's title and subtitle are the one heading); it stays in
 * the document, visually hidden, for assistive technology and the PNG export, which writes it into the image.
 */
function AxisCaption({ children, testId }: { children?: string; align?: 'left' | 'center'; inset?: number; testId: string }) {
  if (!children) return null;
  return (
    <Typography variant="caption" component="div" sx={visuallyHiddenSx} data-testid={testId} data-axis-title>
      {children}
    </Typography>
  );
}

/** Chart summary when the caller gave none: the titles say what is drawn. */
function autoSummary(summary: string | undefined, xAxisTitle?: string, yAxisTitle?: string): string | undefined {
  if (summary) return summary;
  if (!yAxisTitle) return undefined;
  return xAxisTitle ? `${yAxisTitle} by ${xAxisTitle}` : yAxisTitle;
}

/** Sort from two rows. Top-N toggles only when a choice would hide rows. */
function renderChartControls(
  enabled: boolean,
  total: number,
  shown: number,
  state: ChartControlsState,
  onChange: (next: ChartControlsState) => void,
  extra?: { caption?: string | null; timeAxis?: boolean },
) {
  if (!enabled || total < 2) return null;
  return (
    <ChartControls
      value={state}
      onChange={onChange}
      shown={shown}
      total={total}
      showTopN={total >= CONTROLS_MIN_ROWS}
      timeAxis={extra?.timeAxis}
      caption={extra?.caption}
    />
  );
}

/** Keyboard path for the same category or period a pointer click would filter. */
function ChartDatumActions({
  heading,
  items,
}: {
  heading: string;
  items: { key: string; label: string; onActivate: (e: ReactMouseEvent) => void }[];
}) {
  if (!items.length) return null;
  return (
    <Box component="details" sx={{ mt: 0.5 }} data-testid="chart-datum-actions">
      <Typography component="summary" variant="caption">
        {heading}
      </Typography>
      <Box component="ul" sx={{ m: 0, pl: 2, maxHeight: 160, overflowY: 'auto' }}>
        {items.map((item) => (
          <Box component="li" key={item.key}>
            <ButtonBase
              onClick={item.onActivate}
              aria-label={item.label}
              data-testid="chart-datum-action"
              sx={{
                display: 'inline-flex',
                borderRadius: 1,
                px: 0.5,
                py: 0.25,
                '&:focus-visible': { outline: '2px solid', outlineColor: 'primary.main', outlineOffset: 1 },
              }}
            >
              <Typography variant="caption">{item.label}</Typography>
            </ButtonBase>
          </Box>
        ))}
      </Box>
    </Box>
  );
}

/**
 * Common chart chrome: toolbar (or a standalone "Top N of M" caption), legend, then the figure with
 * the top axis caption, the plot and the bottom axis caption. Controls and legend sit outside the
 * role="img" box so they stay reachable by assistive technology.
 */
function ChartShell({
  widthRef,
  testId,
  toolbar,
  caption,
  legend,
  summary,
  table,
  actions,
  top,
  bottom,
  children,
}: {
  widthRef?: (el: HTMLDivElement | null) => void;
  testId?: string;
  toolbar?: ReactNode;
  caption?: string | null;
  legend?: ReactNode;
  summary?: string;
  table?: ChartDataTable;
  /** Keyboard equivalents, outside the drawing. */
  actions?: ReactNode;
  top?: ReactNode;
  bottom?: ReactNode;
  children: ReactNode;
}) {
  const body = (
    <>
      {top}
      {children}
      {bottom}
    </>
  );
  return (
    <Box ref={widthRef} sx={{ minWidth: 0 }} data-testid={testId}>
      {toolbar}
      {!toolbar && caption ? (
        <Typography variant="caption" color="text.secondary" component="div" sx={{ textAlign: 'right', mb: 0.5 }} data-testid="chart-topn-caption">
          {caption}
        </Typography>
      ) : null}
      {legend}
      {summary ? (
        <ChartFigure summary={summary} table={table}>
          {body}
        </ChartFigure>
      ) : (
        body
      )}
      {actions}
    </Box>
  );
}

const isMoney = (unit?: MeasureUnit) => unit === 'zar' || unit === 'usd';

/* ------------------------------------------------------------------------------------------------
 * CategoryBars: one value per category; vertical or horizontal by label length and count.
 * ---------------------------------------------------------------------------------------------- */

type Row = Record<string, unknown>;

export function CategoryBars({
  data,
  x,
  y,
  height,
  colorBy,
  format,
  unit,
  xAxisTitle,
  yAxisTitle,
  layout = 'auto',
  horizontal = false,
  timeAxis = false,
  controls = true,
  initial,
  legend = false,
  summary,
  onRowClick,
  testId,
}: {
  data: Row[];
  x: string;
  y: string;
  /** Plot height for vertical bars; horizontal bars grow with the row count (at least this). */
  height?: number;
  colorBy?: (row: Row) => string;
  /** Override for every value text; prefer `unit`. */
  format?: (v: number) => string;
  unit?: MeasureUnit;
  /** Title of the category axis (`x`), whatever the orientation. */
  xAxisTitle?: string;
  /** Title of the value axis, unit included ("Outstanding (R)"). */
  yAxisTitle?: string;
  layout?: 'auto' | 'vertical' | 'horizontal';
  /** Always horizontal (same as `layout="horizontal"`). */
  horizontal?: boolean;
  /** Categories are periods: never flipped, no toolbar. */
  timeAxis?: boolean;
  /** Top N / sort toolbar; pass `false` for ordered buckets. */
  controls?: ChartControlsProp;
  /** Saved top N and sort. Used when `controls` is not an object the parent owns. */
  initial?: ChartControlsState;
  /** Legend for the single series (off by default). */
  legend?: boolean;
  summary?: string;
  onRowClick?: (row: Row, e?: ChartClickEvent) => void;
  testId?: string;
}) {
  const c = useChartTheme();
  const motion = useChartMotion();
  const [widthRef, measured] = useElementWidth<HTMLDivElement>();
  const width = measured || FALLBACK_WIDTH;
  useUntitledWarning('CategoryBars', xAxisTitle, yAxisTitle);
  const name = (r: Row) => String(r[x] ?? '');
  const ctl = useChartControls(initial ?? { topN: 10, sort: { by: 'value', dir: 'desc' } }, timeAxis ? false : controls);
  const { shown, total } = ctl.enabled
    ? applyTopN(sortRows(data, ctl.state.sort, { name, value: (r) => toNumber(r[y]) }), ctl.state.topN)
    : { shown: data, total: data.length };
  const labels = shown.map(name);
  const isHorizontal =
    chooseCategoryLayout(labels, { timeAxis, force: horizontal ? 'horizontal' : layout === 'auto' ? undefined : layout }) === 'horizontal';
  const axisMax = shown.reduce((m, r) => Math.max(m, Math.abs(toNumber(r[y]) ?? 0)), 0);
  const axisMin = shown.reduce((m, r) => Math.min(m, toNumber(r[y]) ?? 0), 0);
  const fmt = chartFormatters(unit, format, undefined, axisMax);
  const valueAxis = zeroValueAxis(axisMax, axisMin, unit, format);
  const titled = Boolean(xAxisTitle || yAxisTitle);
  const valueWidth = isMoney(unit) ? 68 : 56;
  const bottom = bottomAxisLayout(labels, Math.max(40, width - valueWidth - 12));
  const left = leftAxisLayout(labels, width);
  const plotHeight = isHorizontal ? Math.max(height ?? 0, 96, shown.length * left.rowHeight + 36) : height;
  const figureSummary = autoSummary(summary, xAxisTitle, yAxisTitle);
  const table: ChartDataTable | undefined = figureSummary
    ? {
        caption: figureSummary,
        columns: [xAxisTitle ?? x, yAxisTitle ?? y],
        rows: shown.map((r) => [name(r), cellText(fmt.full, r[y])]),
      }
    : undefined;
  const click = onRowClick
    ? (state: unknown, _index?: number, e?: ChartClickEvent) => {
        const payload = (state as { payload?: Row }).payload;
        if (payload) onRowClick(payload, e);
      }
    : undefined;
  return (
    <ChartShell
      widthRef={widthRef}
      testId={testId}
      toolbar={
        renderChartControls(ctl.enabled, total, shown.length, ctl.state, ctl.setState)
      }
      caption={topNCaption(shown.length, total)}
      legend={legend ? <ChartLegend items={[{ label: yAxisTitle ?? y, color: c.primary }]} /> : null}
      summary={figureSummary}
      table={table}
      actions={
        onRowClick ? (
          <ChartDatumActions
            heading="Filter by category"
            items={shown.map((r, i) => ({
              key: String(i),
              label: `Filter by ${name(r)}`,
              onActivate: (e) => onRowClick(r, e),
            }))}
          />
        ) : null
      }
      top={<AxisCaption testId="chart-axis-title-top">{isHorizontal ? xAxisTitle : yAxisTitle}</AxisCaption>}
      bottom={
        <AxisCaption testId="chart-axis-title-bottom" align="center" inset={isHorizontal ? left.width : valueWidth}>
          {isHorizontal ? yAxisTitle : xAxisTitle}
        </AxisCaption>
      }
    >
      <ChartFrame height={plotHeight}>
        <BarChart
          data={shown}
          layout={isHorizontal ? 'vertical' : 'horizontal'}
          margin={{ top: 8, right: isHorizontal ? valueAxisRightPad(axisMax, fmt.tick) : 12, left: isHorizontal ? 8 : titled ? 0 : -12, bottom: 0 }}
        >
          <CartesianGrid {...gridProps(c, isHorizontal ? 'x' : 'y')} />
          {/* Recharts does not traverse Fragments — axes must be direct children. */}
          {isHorizontal ? (
            <XAxis type="number" tick={{ fill: c.axis, fontSize: 11 }} tickFormatter={fmt.tick} axisLine={false} tickLine={false} {...valueAxis} />
          ) : (
            <XAxis
              dataKey={x}
              tick={categoryTick({ orientation: 'bottom', maxChars: bottom.maxChars, angled: bottom.angled, fill: c.axis, fontSize: 10.5 })}
              height={bottom.height}
              axisLine={{ stroke: c.grid }}
              tickLine={false}
              interval={0}
            />
          )}
          {isHorizontal ? (
            <YAxis
              type="category"
              dataKey={x}
              tick={categoryTick({ orientation: 'left', maxChars: left.maxChars, fill: c.axis })}
              width={left.width}
              axisLine={{ stroke: c.grid }}
              tickLine={false}
              interval={0}
            />
          ) : (
            <YAxis tick={{ fill: c.axis, fontSize: 11 }} tickFormatter={fmt.tick} axisLine={false} tickLine={false} width={valueWidth} {...valueAxis} />
          )}
          <Tooltip {...c.tooltip} formatter={(v) => fmt.full(Number(v))} cursor={{ fill: c.cursor }} />
          <Bar
            {...motion}
            dataKey={y}
            name={yAxisTitle ?? y}
            radius={isHorizontal ? [0, 3, 3, 0] : [3, 3, 0, 0]}
            fill={c.primary}
            maxBarSize={44}
            cursor={onRowClick ? 'pointer' : undefined}
            onClick={click}
          >
            {colorBy ? shown.map((row, i) => <Cell key={i} fill={colorBy(row)} />) : null}
          </Bar>
        </BarChart>
      </ChartFrame>
    </ChartShell>
  );
}

/* ------------------------------------------------------------------------------------------------
 * PairedBars: two values per category (plan vs shipped, last year vs this year).
 * ---------------------------------------------------------------------------------------------- */

export function PairedBars({
  data,
  x,
  a,
  b,
  aLabel,
  bLabel,
  height,
  format,
  unit,
  xAxisTitle,
  yAxisTitle,
  layout = 'auto',
  timeAxis = false,
  controls = true,
  summary,
  testId,
}: {
  data: Row[];
  x: string;
  a: string;
  b: string;
  aLabel: string;
  bLabel: string;
  height?: number;
  format?: (v: number) => string;
  unit?: MeasureUnit;
  /** Title of the category axis (`x`), whatever the orientation. */
  xAxisTitle?: string;
  /** Title of the value axis, unit included. */
  yAxisTitle?: string;
  layout?: 'auto' | 'vertical' | 'horizontal';
  /** Categories are periods (quarters): never flipped, no toolbar. */
  timeAxis?: boolean;
  /** Top N / sort toolbar (sorts by the `b` series); starts in the caller's order. */
  controls?: ChartControlsProp;
  summary?: string;
  testId?: string;
}) {
  const c = useChartTheme();
  const motion = useChartMotion();
  const [widthRef, measured] = useElementWidth<HTMLDivElement>();
  const width = measured || FALLBACK_WIDTH;
  useUntitledWarning('PairedBars', xAxisTitle, yAxisTitle);
  const name = (r: Row) => String(r[x] ?? '');
  // Callers order these rows on purpose (strategic customers first): start "As listed".
  const ctl = useChartControls({ topN: 10, sort: { by: 'period' } }, timeAxis ? false : controls);
  const { shown, total } = ctl.enabled
    ? applyTopN(sortRows(data, ctl.state.sort, { name, value: (r) => toNumber(r[b]) }), ctl.state.topN)
    : { shown: data, total: data.length };
  const labels = shown.map(name);
  const isHorizontal = chooseCategoryLayout(labels, { timeAxis, force: layout === 'auto' ? undefined : layout }) === 'horizontal';
  const axisMax = shown.reduce((m, r) => Math.max(m, Math.abs(toNumber(r[a]) ?? 0), Math.abs(toNumber(r[b]) ?? 0)), 0);
  const axisMin = shown.reduce((m, r) => Math.min(m, toNumber(r[a]) ?? 0, toNumber(r[b]) ?? 0), 0);
  const fmt = chartFormatters(unit, format, undefined, axisMax);
  const valueAxis = zeroValueAxis(axisMax, axisMin, unit, format);
  const titled = Boolean(xAxisTitle || yAxisTitle);
  const valueWidth = isMoney(unit) ? 68 : 56;
  const bottom = bottomAxisLayout(labels, Math.max(40, width - valueWidth - 12));
  const left = leftAxisLayout(labels, width, undefined, 34);
  const plotHeight = isHorizontal ? Math.max(height ?? 0, 96, shown.length * left.rowHeight + 36) : height;
  const figureSummary = autoSummary(summary, xAxisTitle, yAxisTitle);
  const table: ChartDataTable | undefined = figureSummary
    ? {
        caption: figureSummary,
        columns: [xAxisTitle ?? x, aLabel, bLabel],
        rows: shown.map((r) => [name(r), cellText(fmt.full, r[a]), cellText(fmt.full, r[b])]),
      }
    : undefined;
  return (
    <ChartShell
      widthRef={widthRef}
      testId={testId}
      toolbar={
        renderChartControls(ctl.enabled, total, shown.length, ctl.state, ctl.setState)
      }
      caption={topNCaption(shown.length, total)}
      legend={
        <ChartLegend
          items={[
            { label: aLabel, color: c.muted },
            { label: bLabel, color: c.primary },
          ]}
        />
      }
      summary={figureSummary}
      table={table}
      top={<AxisCaption testId="chart-axis-title-top">{isHorizontal ? xAxisTitle : yAxisTitle}</AxisCaption>}
      bottom={
        <AxisCaption testId="chart-axis-title-bottom" align="center" inset={isHorizontal ? left.width : valueWidth}>
          {isHorizontal ? yAxisTitle : xAxisTitle}
        </AxisCaption>
      }
    >
      <ChartFrame height={plotHeight}>
        <BarChart
          data={shown}
          layout={isHorizontal ? 'vertical' : 'horizontal'}
          margin={{ top: 8, right: isHorizontal ? valueAxisRightPad(axisMax, fmt.tick) : 12, left: isHorizontal ? 8 : titled ? 0 : -12, bottom: 0 }}
        >
          <CartesianGrid {...gridProps(c, isHorizontal ? 'x' : 'y')} />
          {isHorizontal ? (
            <XAxis type="number" tick={{ fill: c.axis, fontSize: 11 }} tickFormatter={fmt.tick} axisLine={false} tickLine={false} {...valueAxis} />
          ) : (
            <XAxis
              dataKey={x}
              tick={categoryTick({ orientation: 'bottom', maxChars: bottom.maxChars, angled: bottom.angled, fill: c.axis, fontSize: 10.5 })}
              height={bottom.height}
              axisLine={{ stroke: c.grid }}
              tickLine={false}
              interval={0}
            />
          )}
          {isHorizontal ? (
            <YAxis
              type="category"
              dataKey={x}
              tick={categoryTick({ orientation: 'left', maxChars: left.maxChars, fill: c.axis })}
              width={left.width}
              axisLine={{ stroke: c.grid }}
              tickLine={false}
              interval={0}
            />
          ) : (
            <YAxis tick={{ fill: c.axis, fontSize: 11 }} tickFormatter={fmt.tick} axisLine={false} tickLine={false} width={valueWidth} {...valueAxis} />
          )}
          <Tooltip {...c.tooltip} formatter={(v) => fmt.full(Number(v))} cursor={{ fill: c.cursor }} />
          <Bar {...motion} dataKey={a} name={aLabel} fill={c.muted} radius={isHorizontal ? [0, 3, 3, 0] : [3, 3, 0, 0]} maxBarSize={isHorizontal ? 12 : 28} />
          <Bar {...motion} dataKey={b} name={bLabel} fill={c.primary} radius={isHorizontal ? [0, 3, 3, 0] : [3, 3, 0, 0]} maxBarSize={isHorizontal ? 12 : 28} />
        </BarChart>
      </ChartFrame>
    </ChartShell>
  );
}

/* ------------------------------------------------------------------------------------------------
 * TrendChart: values over a time axis; line, area and bar series, optionally stacked.
 * ---------------------------------------------------------------------------------------------- */

export function TrendChart({
  data,
  x,
  series: allSeries,
  height,
  format,
  unit,
  xAxisTitle,
  yAxisTitle,
  yRightAxisTitle,
  xTickFormat,
  yScale = 'zero',
  lastPointLabel = false,
  legend,
  stack = false,
  summary,
  table,
  onPointClick,
  onSeriesClick,
  selectedSeries,
  testId,
  categoryAxis = false,
  initialControls,
  datumActions,
  rankKey,
  reference,
}: {
  data: Row[];
  x: string;
  series: {
    key: string;
    label: string;
    kind: 'line' | 'area' | 'bar';
    tone?: ChartTone;
    clickable?: boolean;
    axis?: 'left' | 'right';
    unit?: MeasureUnit;
    dash?: string;
    /** Series with the same key share ONE legend entry (a comparison draws one series per category, but means "current" and "previous"). */
    legendKey?: string;
    legendLabel?: string;
  }[];
  height?: number;
  format?: (v: number) => string;
  unit?: MeasureUnit;
  /** Title of the time axis ("Week", "Quarter"). */
  xAxisTitle?: string;
  /** Title of the value axis, unit included ("Sell-out (units)"). */
  yAxisTitle?: string;
  yRightAxisTitle?: string;
  xTickFormat?: (v: unknown) => string;
  /** 'zero' (default) anchors the axis at 0 — right for volumes. 'fit' zooms to the data — right for prices/rates. */
  yScale?: 'zero' | 'fit';
  /** Direct-label the last point of the first line/area series (reports). Off by default. */
  lastPointLabel?: boolean;
  /** Legend; on by default only when there is more than one series. */
  legend?: boolean;
  /** Stack bars with bars and areas with areas (dashboards: each period split by a category). */
  stack?: boolean;
  /** Accessible name; defaults to the axis titles. With a name the chart also gets a hidden data table. */
  summary?: string;
  table?: ChartDataTable;
  /** A click on the plot hands back the x row under the pointer (a period, or a category). */
  onPointClick?: (row: Row, index: number, e?: ChartClickEvent) => void;
  /** A click on a legend item (a series). Legend items are buttons when set. */
  onSeriesClick?: (seriesKey: string, e?: ChartClickEvent) => void;
  selectedSeries?: string[];
  testId?: string;
  /** Categories, not time: wrapped ticks, top N / sort, and horizontal bars when labels are long. */
  categoryAxis?: boolean;
  /** Saved top N and sort. Viewer changes stay local until this value changes. */
  initialControls?: ChartControlsState;
  /** Keyboard list for the same points a click would filter. */
  datumActions?: 'category' | 'period';
  /**
   * Category charts rank rows by this field (the row's own figure). Without it rows rank by the first series, which is only
   * right when every row has a value for that series; a chart with one series per category sets it.
   */
  rankKey?: string;
  /** Horizontal target line on the value axis (Dashboard V2 trend target per period); time charts only. */
  reference?: { value: number; label: string };
}) {
  const c = useChartTheme();
  const motion = useChartMotion();
  useUntitledWarning('TrendChart', xAxisTitle, yAxisTitle);
  const [widthRef, measured] = useElementWidth<HTMLDivElement>();
  const width = measured || FALLBACK_WIDTH;
  const labelOf = (r: Row) => (xTickFormat ? xTickFormat(r[x]) : String(r[x] ?? ''));
  const ctl = useChartControls(initialControls ?? { topN: 10, sort: { by: 'value', dir: 'desc' } }, categoryAxis ? true : false);
  const ranked = categoryAxis
    ? applyTopN(
        sortRows(data, ctl.state.sort, { name: labelOf, value: (r) => toNumber(rankKey ? r[rankKey] : allSeries[0] ? r[allSeries[0].key] : null) }),
        ctl.state.topN,
      )
    : { shown: data, total: data.length };
  const plotted = ranked.shown;
  // A series whose figures all sit in rows the top N left out is not drawn, so it is not listed: 10 bars, 10 legend entries
  // (a series with no figure anywhere stays listed: it says the measure was asked for and is empty).
  const series = categoryAxis
    ? allSeries.filter((s) => plotted.some((r) => r[s.key] != null) || !data.some((r) => r[s.key] != null))
    : allSeries;
  const maxOf = (keys: string[]) => plotted.reduce((m, r) => keys.reduce((n, key) => Math.max(n, Math.abs(toNumber(r[key]) ?? 0)), m), 0);
  const fmt = chartFormatters(unit, format, undefined, maxOf(series.map((s) => s.key)));
  const seriesFmt = (s: (typeof series)[number]) => chartFormatters(s.unit ?? unit, format, undefined, maxOf([s.key]));
  const hasRight = series.some((s) => s.axis === 'right');
  const leftSeries = series.filter((s) => s.axis !== 'right');
  const rightSeries = series.filter((s) => s.axis === 'right');
  const leftFmt = chartFormatters(leftSeries[0]?.unit ?? unit, format, undefined, maxOf(leftSeries.map((s) => s.key)));
  const rightUnit = rightSeries[0]?.unit ?? unit;
  const rightFmt = chartFormatters(rightUnit, format, undefined, maxOf(rightSeries.map((s) => s.key)));
  const axisDomain = (ss: typeof series): [(v: number) => number, (v: number) => number] | ['auto', 'auto'] =>
    ss.some((s) => s.kind === 'bar') ? [(v) => Math.min(0, v), (v) => Math.max(0, v)] : ['auto', 'auto'];
  // Value axis from 0 (D4): four round ticks over what is drawn: stacked totals when stacked, and the target line.
  const extent = (ss: typeof series, withReference: boolean) => {
    let hi = withReference && reference ? reference.value : 0;
    let lo = withReference && reference ? Math.min(0, reference.value) : 0;
    const stacked = stack && !hasRight;
    for (const r of plotted) {
      const vals = ss.map((s) => ({ s, v: toNumber(r[s.key]) ?? 0 }));
      for (const { v } of vals) {
        hi = Math.max(hi, v);
        lo = Math.min(lo, v);
      }
      if (stacked) {
        for (const kind of ['bar', 'area'] as const) {
          const sum = vals.filter(({ s }) => s.kind === kind).reduce((m, { v }) => m + Math.max(0, v), 0);
          hi = Math.max(hi, sum);
        }
      }
    }
    return { hi, lo };
  };
  const leftExtent = extent(hasRight ? leftSeries : series, true);
  const rightExtent = extent(rightSeries, false);
  const leftAxis =
    yScale === 'zero' ? zeroValueAxis(leftExtent.hi, leftExtent.lo, hasRight ? (leftSeries[0]?.unit ?? unit) : unit, format) : null;
  const rightAxis = hasRight ? zeroValueAxis(rightExtent.hi, rightExtent.lo, rightUnit, format) : null;
  // Time axis (D5): month ticks, never week codes; the tooltip keeps the period label as it is.
  const months = categoryAxis
    ? null
    : monthTicks(
        plotted.map((r) => r[x]),
        6,
        plotted.every((r) => typeof r.bucket_start === 'string') ? plotted.map((r) => r.bucket_start) : undefined,
      );
  // Lines (D7): over 26 points a 2px line with a soft fill and a hollow end marker; 26 or fewer, a 2.5px line with a
  // hollow dot on every point and values on the first, highest and last point.
  const sparse = !categoryAxis && plotted.length <= 26;
  const strokeW = sparse ? 2.5 : 2;
  const showLegend = legend ?? (series.length > 1 || Boolean(reference));
  const colorOf = (s: (typeof series)[number], i: number) =>
    s.tone ? toneColor(c, s.tone) : series.length > 1 ? c.series[i % c.series.length] : c.primary;
  // One legend entry per legendKey (the first series with it); series without a key keep their own entry.
  const legendEntries = series
    .map((s, i) => ({ s, i }))
    .filter(({ s }, n, all) => !s.legendKey || all.findIndex((o) => o.s.legendKey === s.legendKey) === n);
  const labelled = lastPointLabel && !(sparse && !categoryAxis) ? series.find((s) => s.kind !== 'bar')?.key : undefined;
  const lastIndex = plotted.length - 1;
  // Over time, one solid line or area gets a soft fill fading to transparent (several fills would muddy each other),
  // and every solid line or area ends on a hollow marker at its last reported point.
  const gradientId = `trend-fill-${useId().replace(/[^a-zA-Z0-9_-]/g, '')}`;
  const trendLines = categoryAxis ? [] : series.filter((s) => s.kind !== 'bar');
  const softFill = !sparse && !stack && trendLines.length === 1 && !trendLines[0].dash ? trendLines[0].key : undefined;
  // Value labels for the one solid line: first, highest and last point (sparse only).
  const solidTrend = trendLines.filter((s) => !s.dash);
  const valued = solidTrend.length === 1 && !stack && sparse ? solidTrend[0] : undefined;
  // A first or last point below its neighbour is labelled underneath, clear of the line (and a target) running above it.
  const valueLabelAt = new Map<number, { anchor: 'start' | 'middle' | 'end'; below: boolean }>();
  if (valued) {
    const pts = plotted
      .map((r, n) => ({ n, v: toNumber(r[valued.key]) }))
      .filter((pt): pt is { n: number; v: number } => pt.v != null);
    if (pts.length) {
      const top = pts.reduce((m, pt) => (pt.v > m.v ? pt : m), pts[0]);
      const first = pts[0];
      const last = pts[pts.length - 1];
      valueLabelAt.set(first.n, { anchor: 'start', below: first !== top && pts.length > 1 && pts[1].v > first.v });
      valueLabelAt.set(last.n, { anchor: 'end', below: last !== top && pts.length > 1 && pts[pts.length - 2].v > last.v });
      if (!valueLabelAt.has(top.n)) valueLabelAt.set(top.n, { anchor: 'middle', below: false });
    }
  }
  const lastValued = (key: string) => {
    for (let n = plotted.length - 1; n >= 0; n -= 1) if (toNumber(plotted[n][key]) != null) return n;
    return -1;
  };
  const endMarker = (s: (typeof series)[number], color: string) => {
    if (categoryAxis || s.dash) return false;
    const at = lastValued(s.key);
    const fmtS = seriesFmt(s);
    return function TrendEndMarker(p: { index?: number; cx?: number; cy?: number; value?: unknown }) {
      if (p.cx == null || p.cy == null || p.index == null) return <g key={`d${p.index}`} />;
      const last = p.index === at;
      const raw = Array.isArray(p.value) ? p.value[1] : p.value;
      if ((!last && !sparse) || toNumber(raw) == null) return <g key={`d${p.index}`} />;
      const placed = s.key === valued?.key ? valueLabelAt.get(p.index) : undefined;
      const anchor = placed?.anchor;
      return (
        <g key={`d${p.index}`}>
          <circle
            cx={p.cx}
            cy={p.cy}
            r={sparse ? 3 : 3.5}
            fill={c.paper}
            stroke={color}
            strokeWidth={2}
            data-testid={last ? 'trend-last-marker' : 'trend-dot'}
          />
          {anchor ? (
            <text
              x={p.cx + (anchor === 'start' ? -2 : anchor === 'end' ? 2 : 0)}
              y={placed?.below ? p.cy + 17 : p.cy - 9}
              textAnchor={anchor}
              fill={c.text}
              fontSize={11}
              fontWeight={600}
              // A halo in the card colour: a target or another line behind the label never reads as part of it.
              stroke={c.paper}
              strokeWidth={3}
              strokeLinejoin="round"
              paintOrder="stroke"
              data-testid="trend-value-label"
            >
              {fmtS.label(Number(toNumber(raw)))}
            </text>
          ) : null}
        </g>
      );
    };
  };
  const titled = Boolean(xAxisTitle || yAxisTitle);
  const valueWidth = isMoney(unit) ? 68 : yScale === 'fit' ? 64 : 60;
  const categoryLabels = plotted.map(labelOf);
  const bottom = bottomAxisLayout(categoryLabels, Math.max(40, width - valueWidth - 12));
  const left = leftAxisLayout(categoryLabels, width);
  const timeAxis = timeAxisLayout(
    plotted.map((r) => (xTickFormat ? xTickFormat(r[x]) : String(r[x] ?? ''))),
    width - valueWidth - (hasRight ? valueWidth : 0) - 24,
  );
  const categoryHorizontal =
    categoryAxis && !hasRight && series.every((s) => s.kind === 'bar') && chooseCategoryLayout(categoryLabels) === 'horizontal';
  const plotHeight = categoryHorizontal ? Math.max(height ?? 0, 96, plotted.length * left.rowHeight + 36) : height;
  const figureSummary = autoSummary(summary, xAxisTitle, [yAxisTitle, yRightAxisTitle].filter(Boolean).join(' / '));
  const figureTable: ChartDataTable | undefined =
    table ??
    (figureSummary
      ? {
          caption: figureSummary,
          columns: [xAxisTitle ?? x, ...series.map((s) => (s.unit ? axisTitle(s.label, s.unit) : s.label))],
          rows: plotted.map((r) => [labelOf(r), ...series.map((s) => cellText(seriesFmt(s).full, r[s.key]))]),
        }
      : undefined);
  const lastLabel = labelled
    ? (
        <LabelList
          dataKey={labelled}
          content={(props: { index?: number; x?: number | string; y?: number | string; value?: unknown }) => {
            if (props.index !== lastIndex || props.value == null) return null;
            return (
              <text
                x={Number(props.x)}
                y={Number(props.y) - 8}
                textAnchor="end"
                fill={c.text}
                fontSize={11}
                fontWeight={600}
                data-testid="trend-last-label"
              >
                {seriesFmt(series.find((s) => s.key === labelled)!).label(Number(props.value))}
              </text>
            );
          }}
        />
      )
    : null;
  return (
    <ChartShell
      widthRef={widthRef}
      testId={testId}
      toolbar={renderChartControls(Boolean(categoryAxis && ctl.enabled), ranked.total, plotted.length, ctl.state, ctl.setState)}
      legend={
        showLegend ? (
          <ChartLegend
            items={[
              ...legendEntries.map(({ s, i }) => ({
                // With a target and one series, the series is "Actual" against it (D8).
                label:
                  reference && !categoryHorizontal && legendEntries.length === 1
                    ? 'Actual'
                    : s.legendKey
                      ? (s.legendLabel ?? s.label)
                      : hasRight
                        ? `${s.label} (${s.axis ?? 'left'} axis)`
                        : s.label,
                color: colorOf(s, i),
                clickable: s.clickable && !s.legendKey,
                selected: selectedSeries?.includes(s.key),
              })),
              ...(reference && !categoryHorizontal ? [{ label: reference.label, color: c.warning, dashed: true, clickable: false }] : []),
            ]}
            onItemClick={onSeriesClick ? (i, e) => (legendEntries[i] ? onSeriesClick(legendEntries[i].s.key, e) : undefined) : undefined}
          />
        ) : null
      }
      summary={figureSummary}
      table={figureTable}
      actions={
        datumActions && onPointClick ? (
          <ChartDatumActions
            heading={datumActions === 'period' ? 'Filter by period' : 'Filter by category'}
            items={plotted.map((r, i) => ({
              key: String(i),
              label: `Filter by ${labelOf(r)}`,
              onActivate: (e) => onPointClick(r, i, e),
            }))}
          />
        ) : null
      }
      top={<Stack direction="row" justifyContent="space-between" flexWrap="wrap" useFlexGap spacing={1}>
        <AxisCaption testId="chart-axis-title-top">{yAxisTitle}</AxisCaption>
        {yRightAxisTitle ? <AxisCaption testId="chart-axis-title-right">{yRightAxisTitle}</AxisCaption> : null}
      </Stack>}
      bottom={
        <AxisCaption testId="chart-axis-title-bottom" align="center" inset={categoryHorizontal ? left.width : valueWidth}>
          {xAxisTitle}
        </AxisCaption>
      }
    >
      <ChartFrame height={categoryAxis ? plotHeight : height}>
        <ComposedChart
          data={categoryAxis ? plotted : data}
          {...(categoryHorizontal ? { layout: 'vertical' as const } : {})}
          margin={{ top: lastPointLabel || valued ? 18 : 8, right: categoryHorizontal ? valueAxisRightPad(maxOf(series.map((s) => s.key)), fmt.tick) : 12, left: titled ? 0 : -12, bottom: 0 }}
          style={onPointClick ? { cursor: 'pointer' } : undefined}
          onClick={
            onPointClick
              ? (state: unknown, e?: ChartClickEvent) => {
                  const row = categoryAxis ? plotted : data;
                  const i = (state as { activeTooltipIndex?: number } | null)?.activeTooltipIndex;
                  if (typeof i === 'number' && row[i]) onPointClick(row[i], i, e);
                }
              : undefined
          }
        >
          <CartesianGrid {...gridProps(c, categoryHorizontal ? 'x' : 'y')} />
          {categoryHorizontal ? (
            <XAxis type="number" tick={{ fill: c.axis, fontSize: 11 }} tickFormatter={fmt.tick} axisLine={false} tickLine={false} {...leftAxis} />
          ) : categoryAxis ? (
            <XAxis dataKey={x} tick={categoryTick({ orientation: 'bottom', maxChars: bottom.maxChars, angled: bottom.angled, fill: c.axis, fontSize: 10.5, format: xTickFormat })}
              height={bottom.height} interval={0} axisLine={{ stroke: c.grid }} tickLine={false} />
          ) : months ? (
            // At most six month ticks; a narrow card drops any that would touch ("Apr 2024 Oct 2024" side by side).
            <XAxis dataKey={x} tick={{ fill: c.axis, fontSize: 11 }} ticks={months.ticks as (string | number)[]} tickFormatter={months.label}
              interval="preserveStart" minTickGap={12} axisLine={{ stroke: c.grid }} tickLine={false} padding={{ left: 4, right: 16 }} />
          ) : (
            <XAxis dataKey={x} tick={{ fill: c.axis, fontSize: 11 }} tickFormatter={xTickFormat} axisLine={{ stroke: c.grid }} tickLine={false}
              interval={timeAxis.interval} padding={{ left: 4, right: timeAxis.rightPad }} />
          )}
          {categoryHorizontal ? (
            <YAxis
              type="category"
              dataKey={x}
              tick={categoryTick({ orientation: 'left', maxChars: left.maxChars, fill: c.axis, format: xTickFormat })}
              axisLine={{ stroke: c.grid }}
              tickLine={false}
              width={left.width}
              interval={0}
            />
          ) : (
            <YAxis
              yAxisId={hasRight ? 'left' : 0}
              tick={{ fill: c.axis, fontSize: 11 }}
              tickFormatter={hasRight ? leftFmt.tick : fmt.tick}
              axisLine={false}
              tickLine={false}
              width={valueWidth}
              domain={hasRight ? axisDomain(leftSeries) : yScale === 'fit' ? ['auto', 'auto'] : [0, 'auto']}
              {...leftAxis}
            />
          )}
          {hasRight ? <YAxis yAxisId="right" orientation="right" tick={{ fill: c.axis, fontSize: 11 }}
            tickFormatter={rightFmt.tick} axisLine={false} tickLine={false} width={isMoney(rightUnit) ? 68 : 60}
            domain={axisDomain(rightSeries)} {...rightAxis} /> : null}
          <Tooltip {...c.tooltip} labelFormatter={(v) => xTickFormat ? xTickFormat(v) : String(v ?? '')}
            formatter={(v, name, item) => {
              const s = series.find((s) => s.key === String(item.dataKey));
              return [(s ? seriesFmt(s) : fmt).full(Number(v)), String(name)];
            }} cursor={{ fill: c.cursor }} />
          {reference && !categoryHorizontal ? (
            <ReferenceLine
              y={reference.value}
              yAxisId={hasRight ? 'left' : 0}
              stroke={c.warning}
              strokeDasharray="5 5"
              strokeWidth={1.5}
              ifOverflow="extendDomain"
              data-testid="chart-target-line"
            />
          ) : null}
          {softFill ? (
            <defs>
              <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor={colorOf(series.find((s) => s.key === softFill)!, series.findIndex((s) => s.key === softFill))} stopOpacity={0.16} />
                <stop offset="100%" stopColor={colorOf(series.find((s) => s.key === softFill)!, series.findIndex((s) => s.key === softFill))} stopOpacity={0} />
              </linearGradient>
            </defs>
          ) : null}
          {softFill && series.find((s) => s.key === softFill)?.kind === 'line' ? (
            // Fill only: no stroke, tooltip row, legend entry or hover dot of its own; the line above it is the series.
            <Area
              yAxisId={hasRight ? series.find((s) => s.key === softFill)?.axis ?? 'left' : 0}
              {...motion}
              key={`${softFill}-fill`}
              dataKey={softFill}
              type="linear"
              stroke="none"
              fill={`url(#${gradientId})`}
              fillOpacity={1}
              dot={false}
              activeDot={false}
              tooltipType="none"
              legendType="none"
              data-testid="trend-soft-fill"
            />
          ) : null}
          {series.map((s, i) =>
            s.kind === 'bar' ? (
              <Bar
                yAxisId={hasRight ? s.axis ?? 'left' : 0}
                {...motion}
                key={`${s.key}-${i}`}
                dataKey={s.key}
                name={s.label}
                fill={colorOf(s, i)}
                stroke={s.dash ? colorOf(s, i) : undefined}
                strokeDasharray={s.dash}
                fillOpacity={s.dash ? 0.35 : 1}
                stackId={stack && !hasRight ? 'bar' : undefined}
                radius={stack ? undefined : [3, 3, 0, 0]}
                maxBarSize={22}
              />
            ) : s.kind === 'area' ? (
              <Area
                yAxisId={hasRight ? s.axis ?? 'left' : 0}
                {...motion}
                key={`${s.key}-${i}`}
                dataKey={s.key}
                name={s.label}
                type="linear"
                stroke={colorOf(s, i)}
                fill={s.key === softFill ? `url(#${gradientId})` : colorOf(s, i)}
                fillOpacity={s.key === softFill ? 1 : stack ? 0.25 : 0.12}
                strokeWidth={strokeW}
                dot={stack ? false : endMarker(s, colorOf(s, i))}
                stackId={stack && !hasRight ? 'area' : undefined}
                strokeDasharray={s.dash}
              >
                {s.key === labelled ? lastLabel : null}
              </Area>
            ) : (
              <Line
                yAxisId={hasRight ? s.axis ?? 'left' : 0}
                {...motion}
                key={`${s.key}-${i}`}
                dataKey={s.key}
                name={s.label}
                type="linear"
                stroke={colorOf(s, i)}
                strokeWidth={strokeW}
                strokeLinecap="round"
                strokeDasharray={s.dash}
                dot={
                  endMarker(s, colorOf(s, i)) ||
                  (s.key === labelled
                    ? (p: { index?: number; cx?: number; cy?: number }) =>
                        p.index === lastIndex && p.cx != null && p.cy != null ? (
                          <circle key="last" cx={p.cx} cy={p.cy} r={3} fill={colorOf(s, i)} />
                        ) : (
                          <g key={`d${p.index}`} />
                        )
                    : false)
                }
              >
                {s.key === labelled ? lastLabel : null}
              </Line>
            ),
          )}
        </ComposedChart>
      </ChartFrame>
    </ChartShell>
  );
}

/* ------------------------------------------------------------------------------------------------
 * RankedBars: horizontal bars, sorted, directly labelled, optional threshold line and state colour.
 * ---------------------------------------------------------------------------------------------- */

export type ScatterPoint = { key: string; label: string; x: number; y: number };
export function ScatterPlot({ data, xUnit, yUnit, xAxisTitle, yAxisTitle, summary,
  height = 220, onPointClick, testId = 'scatter-plot',
}: {
  data: ScatterPoint[]; xUnit: MeasureUnit; yUnit: MeasureUnit;
  xAxisTitle: string; yAxisTitle: string; summary: string; height?: number;
  onPointClick?: (point: ScatterPoint, e?: ChartClickEvent) => void; testId?: string;
}) {
  const c = useChartTheme();
  const motion = useChartMotion();
  const table: ChartDataTable = { caption: summary,
    columns: ['Category', xAxisTitle, yAxisTitle],
    rows: data.map((d) => [d.label, formatChartValue(d.x, xUnit), formatChartValue(d.y, yUnit)]),
  };
  return <ChartShell testId={testId} summary={summary} table={table}
    top={<AxisCaption testId="chart-axis-title-top">{yAxisTitle}</AxisCaption>}
    bottom={<AxisCaption testId="chart-axis-title-bottom" align="center">{xAxisTitle}</AxisCaption>}>
    <ChartFrame height={height}>
      <ScatterChart margin={{ top: 8, right: 16, bottom: 0, left: 8 }}>
        <CartesianGrid stroke={c.grid} />
        <XAxis type="number" dataKey="x" name={xAxisTitle} domain={['auto', 'auto']}
          tick={{ fill: c.axis, fontSize: 11 }} tickFormatter={(v: number) => formatChartValue(v, xUnit, 'tick')}
          axisLine={false} tickLine={false} />
        <YAxis type="number" dataKey="y" name={yAxisTitle} domain={['auto', 'auto']}
          tick={{ fill: c.axis, fontSize: 11 }} tickFormatter={(v: number) => formatChartValue(v, yUnit, 'tick')}
          width={isMoney(yUnit) ? 68 : 60} axisLine={false} tickLine={false} />
        <Tooltip content={({ active, payload }) => {
          const d = payload?.[0]?.payload as ScatterPoint | undefined;
          if (!active || !d) return null;
          return <Box sx={{ p: 1, border: 1, borderColor: 'divider', borderRadius: 1,
            bgcolor: 'background.paper', color: 'text.primary', maxWidth: 280, overflowWrap: 'anywhere' }}>
            <Typography variant="caption" fontWeight={700} display="block">{d.label}</Typography>
            <Typography variant="caption" display="block">{xAxisTitle}: {formatChartValue(d.x, xUnit)}</Typography>
            <Typography variant="caption" display="block">{yAxisTitle}: {formatChartValue(d.y, yUnit)}</Typography>
          </Box>;
        }} />
        <Scatter data={data} fill={c.primary} {...motion}
          cursor={onPointClick ? 'pointer' : undefined}
          onClick={onPointClick ? (entry: unknown, _i: number, e?: ChartClickEvent) => {
            const d = (entry as { payload?: ScatterPoint }).payload;
            if (d) onPointClick(d, e);
          } : undefined} />
      </ScatterChart>
    </ChartFrame>
  </ChartShell>;
}

/**
 * `label` is the full name (sort, tooltip, hidden table, `<title>`). A caller that knows the parts passes `name`
 * (drawn bold) and `detail` (the other breakdowns or a secondary key, drawn smaller on a second line); the
 * chart never splits a joined string itself.
 */
export type RankedBarDatum = { label: string; value: number | null; tone?: ChartTone; key?: string; name?: string; detail?: string };

/** Lines of a ranked-bar label: the name (two lines, or one when a detail line follows) and the detail. */
export function rankedLabelLines(d: Pick<RankedBarDatum, 'label' | 'name' | 'detail'>, maxChars: number): { name: string[]; detail: string | null } {
  const detail = d.detail?.trim() ? d.detail.trim() : null;
  const name = wrapLabel(d.name?.trim() ? d.name : d.label, maxChars, detail ? 1 : 2);
  // The detail is drawn at 10 px against the name's 11 px, so a little more of it fits on the line.
  return { name, detail: detail ? wrapLabel(detail, Math.floor(maxChars * 1.1), 1)[0] : null };
}

function rankedTick(rows: RankedBarDatum[], opts: { maxChars: number; ink: string; fill: string }) {
  return function RankedTick(props: TickProps & { index?: number }) {
    const d = typeof props.index === 'number' ? rows[props.index] : undefined;
    const full = d?.label ?? String(props.payload?.value ?? '');
    const lines = rankedLabelLines(d ?? { label: full }, opts.maxChars);
    const count = lines.name.length + (lines.detail ? 1 : 0);
    const x = Number(props.x);
    const y = Number(props.y);
    return (
      <text x={x} y={y} textAnchor="end" fill={opts.fill} data-testid="chart-category-tick">
        <title>{full}</title>
        {lines.name.map((l, i) => (
          <tspan key={i} x={x} dy={i === 0 ? (count > 1 ? -2.5 : 4) : 13} fontSize={11} fontWeight={650} fill={opts.ink} data-testid="ranked-label-name">
            {l}
          </tspan>
        ))}
        {lines.detail ? (
          <tspan x={x} dy={13} fontSize={10} data-testid="ranked-label-detail">
            {lines.detail}
          </tspan>
        ) : null}
      </text>
    );
  };
}

/** Sort, drop rows without a value, and cap — pure so reports can test it without a renderer. */
export function rankBars(
  data: RankedBarDatum[],
  { sort = 'desc', max = 20 }: { sort?: 'asc' | 'desc' | 'none'; max?: number } = {},
): { shown: RankedBarDatum[]; total: number; withoutValue: number } {
  const valued = data.filter((d): d is RankedBarDatum & { value: number } => d.value != null && Number.isFinite(d.value));
  const sorted =
    sort === 'none'
      ? valued
      : [...valued].sort((a, b) => (sort === 'asc' ? a.value - b.value : b.value - a.value));
  return { shown: sorted.slice(0, max), total: valued.length, withoutValue: data.length - valued.length };
}

/** Round axis: 3–6 ticks on a 1/2/2.5/5 × 10ⁿ step, ending at or just above `max` (0, 2, 4, 6, 8). */
export function niceAxis(max: number, target = 4): { max: number; ticks: number[] } {
  if (!Number.isFinite(max) || max <= 0) return { max: 1, ticks: [0, 1] };
  const raw = max / target;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const step = ([1, 2, 2.5, 5, 10].find((m) => m * mag >= raw) ?? 10) * mag;
  const top = Math.ceil(max / step - 1e-9) * step;
  const ticks: number[] = [];
  for (let t = 0; t <= top + step / 2; t += step) ticks.push(Math.round(t * 1e6) / 1e6);
  return { max: ticks[ticks.length - 1], ticks };
}

const RANK_SORT: Record<'asc' | 'desc' | 'none', RowSort> = {
  asc: { by: 'value', dir: 'asc' },
  desc: { by: 'value', dir: 'desc' },
  none: { by: 'period' },
};

export function RankedBars({
  data,
  format,
  axisFormat,
  unit,
  threshold,
  sort = 'desc',
  max = 10,
  summary,
  labelHeader = 'Item',
  valueHeader = 'Value',
  xAxisTitle,
  yAxisTitle,
  labelWidth,
  rowHeight = 34,
  controls = true,
  initial,
  onRowClick,
  testId = 'ranked-bars',
}: {
  data: RankedBarDatum[];
  /** Direct label + tooltip formatter; overrides `unit`. */
  format?: (v: number) => string;
  /** Axis tick formatter; defaults to `format`. */
  axisFormat?: (v: number) => string;
  unit?: MeasureUnit;
  threshold?: { value: number; label: string };
  /** Starting sort ('none' keeps the caller's order). */
  sort?: 'asc' | 'desc' | 'none';
  /** Starting top N. */
  max?: TopN;
  /** Accessible name of the drawing. */
  summary: string;
  labelHeader?: string;
  valueHeader?: string;
  /** Title of the category (label) axis, e.g. "Customer". */
  xAxisTitle?: string;
  /** Title of the value axis, unit included, e.g. "Units sold (units)". */
  yAxisTitle?: string;
  /** Explicit label column width; otherwise sized to the names, at most 45% of the chart. */
  labelWidth?: number;
  rowHeight?: number;
  controls?: ChartControlsProp;
  initial?: ChartControlsState;
  onRowClick?: (d: RankedBarDatum, e?: ChartClickEvent) => void;
  testId?: string;
}) {
  const c = useChartTheme();
  const motion = useChartMotion();
  const [widthRef, measured] = useElementWidth<HTMLDivElement>();
  const width = measured || FALLBACK_WIDTH;
  useUntitledWarning('RankedBars', xAxisTitle, yAxisTitle);
  const ctl = useChartControls(initial ?? { topN: max, sort: RANK_SORT[sort] }, controls);
  const valued = data.filter((d) => d.value != null && Number.isFinite(d.value));
  const { shown, total } = applyTopN(
    sortRows(valued, ctl.state.sort, { name: (d) => d.label, value: (d) => d.value }),
    ctl.state.topN,
  );
  const maxValue = Math.max(0, ...shown.map((d) => d.value ?? 0), threshold?.value ?? 0);
  const fmt = chartFormatters(unit, format, axisFormat, maxValue);
  // Value axis (D4): four round ticks from 0 over the bars on screen (D10), compact labels unless the caller formats.
  const axisTicks = valueAxisTicks(maxValue);
  const axis = { max: axisTicks[axisTicks.length - 1], ticks: axisTicks };
  const axisTick = (v: number) => (format || axisFormat ? fmt.tick(v) : compactTick(v, unit));
  const labelWidthUsed = labelWidth ?? horizontalLabelWidth(shown.flatMap((d) => [d.name?.trim() ? d.name : d.label, d.detail ?? '']), width);
  const labelChars = Math.max(4, Math.floor((labelWidthUsed - 12) / CHAR_PX));
  const labelLines = Math.max(1, ...shown.map((d) => {
    const l = rankedLabelLines(d, labelChars);
    return l.name.length + (l.detail ? 1 : 0);
  }));
  const left = { width: labelWidthUsed, maxChars: labelChars, rowHeight: Math.max(rowHeight, labelLines * 14 + 10) };
  const height = shown.length * left.rowHeight + (threshold ? 56 : 36);
  const table: ChartDataTable = {
    caption: summary,
    columns: [xAxisTitle ?? labelHeader, yAxisTitle ?? valueHeader],
    rows: shown.map((d) => [d.label, fmt.full(d.value as number)]),
  };
  return (
    <ChartShell
      widthRef={widthRef}
      testId={testId}
      toolbar={
        renderChartControls(ctl.enabled, total, shown.length, ctl.state, ctl.setState)
      }
      caption={topNCaption(shown.length, total)}
      summary={summary}
      table={table}
      actions={
        onRowClick ? (
          <ChartDatumActions
            heading="Filter by category"
            items={shown.map((d, i) => ({
              key: d.key ?? String(i),
              label: `Filter by ${d.label}`,
              onActivate: (e) => onRowClick(d, e),
            }))}
          />
        ) : null
      }
      top={<AxisCaption testId="chart-axis-title-top">{xAxisTitle}</AxisCaption>}
      bottom={
        <AxisCaption testId="chart-axis-title-bottom" align="center" inset={left.width}>
          {yAxisTitle}
        </AxisCaption>
      }
    >
      <ChartFrame height={height}>
        <BarChart
          data={shown}
          layout="vertical"
          margin={{ top: threshold ? 22 : 4, right: 56, left: 4, bottom: 0 }}
          barCategoryGap={8}
        >
          <CartesianGrid {...gridProps(c, 'x')} />
          <XAxis
            type="number"
            domain={[0, axis.max]}
            ticks={axis.ticks}
            tick={{ fill: c.axis, fontSize: 11 }}
            tickFormatter={axisTick}
            axisLine={false}
            tickLine={false}
          />
          <YAxis
            type="category"
            dataKey="label"
            width={left.width}
            // Name bold on its own line(s), the detail smaller beneath; the full name in <title>; rows grow so lines never overlap.
            tick={rankedTick(shown, { maxChars: left.maxChars, ink: c.text, fill: c.axis })}
            axisLine={{ stroke: c.grid }}
            tickLine={false}
            interval={0}
          />
          <Tooltip {...c.tooltip} formatter={(v) => fmt.full(Number(v))} cursor={{ fill: c.cursor }} />
          {threshold ? (
            <ReferenceLine
              x={threshold.value}
              stroke={c.warning}
              strokeDasharray="3 3"
              ifOverflow="extendDomain"
              label={{ value: threshold.label, position: 'top', fill: c.warning, fontSize: 11 }}
            />
          ) : null}
          <Bar
            {...motion}
            dataKey="value"
            name={yAxisTitle ?? valueHeader}
            radius={[0, 3, 3, 0]}
            maxBarSize={26}
            cursor={onRowClick ? 'pointer' : undefined}
            onClick={
              onRowClick
                ? (state: unknown, _index: number, e?: ChartClickEvent) => {
                    const payload = (state as { payload?: RankedBarDatum }).payload;
                    if (payload) onRowClick(payload, e);
                  }
                : undefined
            }
          >
            {shown.map((d, i) => (
              <Cell key={d.key ?? i} fill={toneColor(c, d.tone)} />
            ))}
            <LabelList
              dataKey="value"
              position="right"
              formatter={(v: unknown) => fmt.label(Number(v))}
              style={{ fill: c.text, fontSize: 11, fontWeight: 500 }}
            />
          </Bar>
        </BarChart>
      </ChartFrame>
    </ChartShell>
  );
}

/* ------------------------------------------------------------------------------------------------
 * ShareChart: pie or donut with a legend of full names, values and shares of the full total.
 * ---------------------------------------------------------------------------------------------- */

export type ShareDatum = { label: string; value: number; key?: string; clickable?: boolean };

export function ShareChart({
  data,
  unit = 'number',
  variant = 'pie',
  summary,
  total: totalOverride,
  labelHeader = 'Category',
  valueHeader = 'Value',
  height = 220,
  controls = true,
  onSliceClick,
  selectedKeys,
  testId = 'share-chart',
}: {
  /** Every category: shares are computed against all of them, not only the slices shown. */
  data: ShareDatum[];
  unit?: MeasureUnit;
  variant?: 'pie' | 'donut';
  summary: string;
  /** The whole, when the caller knows it better than the sum of `data`. */
  total?: number;
  labelHeader?: string;
  valueHeader?: string;
  height?: number;
  controls?: ChartControlsProp;
  /** A click on a slice or its legend row (legend rows are buttons when set). */
  onSliceClick?: (d: ShareDatum, e?: ChartClickEvent) => void;
  selectedKeys?: string[];
  testId?: string;
}) {
  const c = useChartTheme();
  const motion = useChartMotion();
  const whole = totalOverride ?? data.reduce((s, d) => s + (Number.isFinite(d.value) ? d.value : 0), 0);
  const ctl = useChartControls({ topN: data.length <= 9 ? 'all' : 5, sort: { by: 'value', dir: 'desc' } }, controls);
  const accessors = { name: (d: ShareDatum) => d.label, value: (d: ShareDatum) => d.value };
  const { shown, total } = applyTopN(sortRows(data, ctl.state.sort, accessors), ctl.state.topN);
  const share = (v: number) => (whole ? `${formatNumber((v / whole) * 100, { digits: 1, minDigits: 1 })}%` : '—');
  const full = (v: number) => formatChartValue(v, unit, 'full');
  const color = (i: number) => c.series[i % c.series.length];
  const caption = shown.length < total ? `Top ${shown.length} of ${total} shown · shares are of the full total` : null;
  const table: ChartDataTable = {
    caption: summary,
    columns: [labelHeader, valueHeader, 'Share'],
    rows: sortRows(data, { by: 'value', dir: 'desc' }, accessors).map((d) => [d.label, full(d.value), share(d.value)]),
  };
  return (
    <ChartShell
      testId={testId}
      toolbar={
        renderChartControls(ctl.enabled, total, shown.length, ctl.state, ctl.setState, { caption })
      }
      caption={caption}
      summary={summary}
      table={table}
    >
      <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2} alignItems={{ xs: 'stretch', sm: 'center' }}>
        <Box sx={{ flex: { sm: '0 0 40%' }, width: { xs: '100%', sm: 'auto' }, height }}>
          <ResponsiveContainer width="100%" height="100%">
            <PieChart>
              <Pie
                data={shown}
                dataKey="value"
                nameKey="label"
                innerRadius={variant === 'donut' ? '55%' : 0}
                outerRadius="90%"
                stroke={c.paper}
                strokeWidth={2}
                {...motion}
                cursor={onSliceClick ? 'pointer' : undefined}
                onClick={
                  onSliceClick
                    ? (entry: unknown, _index: number, e?: ChartClickEvent) => {
                        const d = (entry as { payload?: ShareDatum }).payload;
                        if (d && d.clickable !== false) onSliceClick(d, e);
                      }
                    : undefined
                }
              >
                {shown.map((d, i) => (
                  <Cell key={d.key ?? `${d.label}-${i}`} fill={color(i)} />
                ))}
              </Pie>
              <Tooltip {...c.tooltip} formatter={(v) => `${full(Number(v))} · ${share(Number(v))}`} />
            </PieChart>
          </ResponsiveContainer>
        </Box>
        <Stack component="ul" spacing={0.75} sx={{ flex: 1, minWidth: 0, m: 0, p: 0, listStyle: 'none' }} data-testid="share-chart-legend">
          {shown.map((d, i) => {
            const selected = Boolean(d.key && selectedKeys?.includes(d.key));
            const row = (
              <>
                <Box aria-hidden sx={{ width: 10, height: 10, mt: 0.5, borderRadius: '2px', flexShrink: 0, bgcolor: color(i) }} />
                <Typography variant="caption" sx={{ flex: 1, minWidth: 0, overflowWrap: 'anywhere', textAlign: 'left', fontWeight: selected ? 700 : undefined }}>
                  {d.label}
                </Typography>
                <Typography variant="caption" color="text.secondary" sx={{ whiteSpace: 'nowrap', fontVariantNumeric: 'tabular-nums' }}>
                  {full(d.value)} · {share(d.value)}
                </Typography>
              </>
            );
            return (
              <Stack component="li" key={d.key ?? `${d.label}-${i}`} direction="row" spacing={1} alignItems="flex-start">
                {onSliceClick && d.clickable !== false ? (
                  <ButtonBase
                    onClick={(e) => onSliceClick(d, e)}
                    aria-pressed={selected}
                    aria-label={`Filter by ${d.label}`}
                    data-testid="share-chart-legend-item"
                    sx={{
                      display: 'flex',
                      flex: 1,
                      minWidth: 0,
                      gap: 1,
                      alignItems: 'flex-start',
                      justifyContent: 'flex-start',
                      borderRadius: 1,
                      '&:focus-visible': { outline: '2px solid', outlineColor: 'primary.main', outlineOffset: 1 },
                    }}
                  >
                    {row}
                  </ButtonBase>
                ) : (
                  row
                )}
              </Stack>
            );
          })}
        </Stack>
      </Stack>
    </ChartShell>
  );
}

/** Swatch key for state-coloured bars (colour is never the only channel: labels + this key). */
export function StateKey({ items }: { items: { tone: ChartTone; label: string }[] }) {
  const c = useChartTheme();
  return (
    <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 1.75, mt: 0.5 }} data-testid="chart-state-key">
      {items.map((it) => (
        <Box key={it.label} sx={{ display: 'inline-flex', alignItems: 'center', gap: 0.75 }}>
          <Box component="span" aria-hidden sx={{ width: 10, height: 10, borderRadius: '2px', bgcolor: toneColor(c, it.tone) }} />
          <Typography variant="caption" color="text.secondary">
            {it.label}
          </Typography>
        </Box>
      ))}
    </Box>
  );
}

/* ------------------------------------------------------------------------------------------------
 * Sparkline: a 12-point trend for KPI tiles. Plain SVG (no axes), last point marked.
 * ---------------------------------------------------------------------------------------------- */

export function sparklinePoints(values: number[], width = 200, height = 28, pad = 3): { points: string; last: { x: number; y: number } | null } {
  const v = values.filter((n) => Number.isFinite(n));
  if (v.length === 0) return { points: '', last: null };
  const min = Math.min(...v);
  const max = Math.max(...v);
  const span = max - min || 1;
  const step = v.length > 1 ? width / (v.length - 1) : 0;
  const pts = v.map((n, i) => ({ x: Math.round(i * step * 10) / 10, y: Math.round((pad + (1 - (n - min) / span) * (height - 2 * pad)) * 10) / 10 }));
  return { points: pts.map((p) => `${p.x},${p.y}`).join(' '), last: pts[pts.length - 1] };
}

export function Sparkline({
  values,
  label,
  tone = 'primary',
  height = 28,
}: {
  values: number[];
  /** Accessible description, e.g. "12-week trend, 6.3 to 5.4 weeks". */
  label: string;
  tone?: ChartTone;
  height?: number;
}) {
  const c = useChartTheme();
  const color = toneColor(c, tone);
  const W = 200;
  const { points, last } = sparklinePoints(values, W, height);
  if (!points) return null;
  return (
    <Box sx={{ position: 'relative', width: '100%', height, mt: 1 }} data-testid="sparkline">
      <svg viewBox={`0 0 ${W} ${height}`} preserveAspectRatio="none" width="100%" height={height} role="img" aria-label={label}>
        <polyline fill="none" stroke={color} strokeWidth={1.5} vectorEffect="non-scaling-stroke" points={points} />
      </svg>
      {last ? (
        <Box
          aria-hidden
          sx={{
            position: 'absolute',
            left: `calc(${(last.x / W) * 100}% - 3px)`,
            top: last.y - 3,
            width: 6,
            height: 6,
            borderRadius: '50%',
            bgcolor: color,
          }}
        />
      ) : null}
    </Box>
  );
}

/** Inline proportion bar for grid cells and compact panels (e.g. PO coverage %). */
export function ProportionBar({ value, tone = 'primary', label }: { value: number; tone?: 'primary' | 'success' | 'warning' | 'danger'; label?: string }) {
  const c = useChartTheme();
  const color = tone === 'success' ? c.success : tone === 'warning' ? c.warning : tone === 'danger' ? c.danger : c.primary;
  return (
    <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, width: '100%' }}>
      <Box sx={{ flex: 1, height: 6, borderRadius: 3, bgcolor: 'action.hover', overflow: 'hidden' }}>
        <Box sx={{ width: `${Math.max(0, Math.min(1, value)) * 100}%`, height: '100%', bgcolor: color }} />
      </Box>
      <Typography variant="caption" sx={{ fontVariantNumeric: 'tabular-nums', minWidth: 36, textAlign: 'right' }}>
        {label ?? `${Math.round(value * 100)}%`}
      </Typography>
    </Box>
  );
}
