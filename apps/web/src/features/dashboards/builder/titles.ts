import { breakdownLabel, lowerFirst, measureOf } from './catalog';
import type { CatalogV2 } from './types';

const GRAIN_WORD: Record<string, string> = { week: 'week', month: 'month', quarter: 'quarter', year: 'year' };

/** "Sell-through units by customer and week". */
export function autoTitleV2(catalog: CatalogV2 | null | undefined, measures: string[], breakdowns: string[], grain: string | null): string {
  const labels = measures.map((m) => measureOf(catalog, m)?.label ?? m);
  const what = labels.length <= 2 ? labels.join(' and ') : `${labels[0]} and ${labels.length - 1} more`;
  if (!breakdowns.length) return what || 'Widget';
  const by = breakdowns.map((b) => (b === 'period' ? GRAIN_WORD[grain ?? ''] ?? 'period' : lowerFirst(breakdownLabel(catalog, b))));
  return `${what} by ${by.join(' and ')}`;
}
