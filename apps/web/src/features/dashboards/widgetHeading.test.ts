import { describe, expect, it } from 'vitest';

import { rangeWords } from './builder/dates';
import type { CatalogV2, DefinitionV2 } from './builder/types';
import { headingV1, headingV2 } from './widgetHeading';

describe('widget heading (approved chart board D2)', () => {
  it('a title the first widget editor generated, "<label> (<breakdowns>)", shows as the label; the subtitle carries the rest', () => {
    const h = headingV1('Sell-out units (period by week)', { label: 'Sell-out units' }, ['period'], 'week');
    expect(h).toEqual({ title: 'Sell-out units', subtitle: 'Weekly · All time', generated: true });
  });

  it('a label with its own parentheses still matches: "Pipeline (inbound) (period)" shows as "Pipeline (inbound)"', () => {
    expect(headingV1('Pipeline (inbound) (period)', { label: 'Pipeline (inbound)' }, ['period'], null).title).toBe('Pipeline (inbound)');
  });

  it('the former-label variant counts as generated and shows the current label', () => {
    const h = headingV1('CST sell-through units (customer)', { label: 'Sell-through units', former_labels: ['CST sell-through units'] }, ['customer'], null);
    expect(h.title).toBe('Sell-through units');
    expect(h.subtitle).toBe('By customer · all customers · All time');
  });

  it('the current editor\'s "<label> by <breakdown>" also counts as generated', () => {
    expect(headingV1('Support spend by customer', { label: 'Support spend' }, ['customer'], null).title).toBe('Support spend');
  });

  it('a typed title shows as typed', () => {
    const h = headingV1('Makro weekly units', { label: 'Sell-out units' }, ['period'], 'week');
    expect(h.title).toBe('Makro weekly units');
    expect(h.generated).toBe(false);
    expect(h.subtitle).toBe('Weekly · All time');
  });

  it('v2: grain · scope · range, the generated title reduced to its measure', () => {
    const catalog = {
      measures: [{ id: 'dsi_sellout.units', label: 'Sell-out units' }],
      breakdowns: [{ id: 'customer', label: 'Customer' }],
    } as unknown as CatalogV2;
    const def: DefinitionV2 = { v: 1, query: { measures: ['dsi_sellout.units'], breakdowns: ['period', 'customer'], period: { grain: 'week' } } };
    const h = headingV2('Sell-out units by week and customer', catalog, def, { window: { from: '2026-07-01', to: '2026-09-30' }, filters: [] });
    expect(h.title).toBe('Sell-out units');
    expect(h.subtitle).toBe('Weekly by customer · all customers · quarter ended 30 Sep 2026');
    const filtered = headingV2('Units for Makro', catalog, def, { window: null, filters: ['Customer: Makro'] });
    expect(filtered).toEqual({ title: 'Units for Makro', subtitle: 'Weekly by customer · Customer: Makro · All time', generated: false });
  });

  it('range words', () => {
    expect(rangeWords(null)).toBe('All time');
    expect(rangeWords({ from: '2026-07-01', to: '2026-09-30' })).toBe('quarter ended 30 Sep 2026');
    expect(rangeWords({ from: '2026-09-09', to: '2026-12-01' })).toBe('9 Sep – 1 Dec 2026');
    expect(rangeWords({ from: '2025-12-20', to: '2026-01-03' })).toBe('20 Dec 2025 – 3 Jan 2026');
  });
});
