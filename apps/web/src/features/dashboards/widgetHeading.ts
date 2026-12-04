/**
 * One heading per widget card (approved chart board, 3 Dec 2026, D2): the title says what is measured and the subtitle says
 * grain · scope · range ("Weekly · all customers · quarter ended 30 Sep 2026"). Axis titles are not drawn.
 *
 * A title the builder generated ("Sell-out units (period by week)" from the first widget editor, "Sell-out units by week"
 * from the current ones) shows as the measure alone, because the subtitle carries the breakdown. A title the person typed
 * shows as typed.
 */
import type { DateWindow } from './builder/types';
import { rangeWords } from './builder/dates';
import { breakdownLabel, lowerFirst } from './builder/catalog';
import { autoTitleV2 } from './builder/titles';
import type { CatalogV2, DefinitionV2 } from './builder/types';
import { labelGrainSet } from './types';
import { dimensionLabel } from '@/features/reports/reportPresentation';

import { autoWidgetTitle } from './WidgetEditorDialog';
import { currentTitle } from './widgetModel';

const GRAIN_WORD: Record<string, string> = { day: 'Daily', week: 'Weekly', month: 'Monthly', quarter: 'Quarterly', year: 'Yearly' };

/** "customer" -> "customers", "country" -> "countries"; words already plural stay. */
function plural(word: string): string {
  if (/s$/i.test(word)) return word;
  if (/[^aeiou]y$/i.test(word)) return `${word.slice(0, -1)}ies`;
  return `${word}s`;
}

/** "Weekly by customer", "By distributor and product", or "" with no breakdown. */
function grainPart(grain: string | null | undefined, hasPeriod: boolean, categories: string[]): string {
  const by = categories.length ? `by ${categories.join(' and ')}` : '';
  if (hasPeriod) {
    const word = (grain && GRAIN_WORD[grain]) || 'Over time';
    return by ? `${word} ${by}` : word;
  }
  return by ? by.charAt(0).toUpperCase() + by.slice(1) : '';
}

export type WidgetHeading = { title: string; subtitle: string; generated: boolean };

/** A widget on the governed metric path (definition v1). It runs over all time with no dashboard filters. */
export function headingV1(
  title: string,
  metric: { label?: string; former_labels?: readonly string[] | null } | null | undefined,
  grains: string[],
  periodGrain: string | null | undefined,
): WidgetHeading {
  const label = metric?.label?.trim();
  const labels = [label, ...(metric?.former_labels ?? [])].filter((l): l is string => typeof l === 'string' && l.trim().length > 0);
  const hasPeriod = grains.includes('period');
  const pg = hasPeriod && periodGrain ? ` by ${periodGrain}` : '';
  const generated =
    grains.length > 0 &&
    labels.some(
      (l) =>
        title === `${l} (${labelGrainSet(grains)}${pg})` ||
        title === `${l} (${labelGrainSet(grains)})` ||
        title === autoWidgetTitle(l, grains, (periodGrain ?? null) as Parameters<typeof autoWidgetTitle>[2]),
    );
  const categories = grains.filter((g) => g !== 'period').map((g) => dimensionLabel(g).toLowerCase());
  const scope = categories.length ? `all ${plural(categories[0])}` : '';
  return {
    title: generated && label ? label : currentTitle(title, metric),
    subtitle: [grainPart(periodGrain, hasPeriod, categories), scope, rangeWords(null)].filter(Boolean).join(' · '),
    generated,
  };
}

/** A widget on the data model (definition v2): filters and the date window come from the dashboard or the widget. */
export function headingV2(
  title: string,
  catalog: CatalogV2 | null | undefined,
  def: DefinitionV2,
  run: { window: DateWindow; filters: string[] },
): WidgetHeading {
  const measures = def.query.measures ?? [];
  const breakdowns = def.query.breakdowns ?? [];
  const grain = def.query.period?.grain ?? null;
  const generated = breakdowns.length > 0 && title === autoTitleV2(catalog, measures, breakdowns, grain);
  const hasPeriod = breakdowns.includes('period');
  const categories = breakdowns.filter((b) => b !== 'period').map((b) => lowerFirst(breakdownLabel(catalog, b)));
  const scope = run.filters.length ? run.filters.join(' · ') : categories.length ? `all ${plural(categories[0])}` : '';
  return {
    title: generated ? autoTitleV2(catalog, measures, [], grain) : title,
    subtitle: [grainPart(grain, hasPeriod, categories), scope, rangeWords(run.window)].filter(Boolean).join(' · '),
    generated,
  };
}
