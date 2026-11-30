import { describe, expect, it } from 'vitest';

import { prepareTarget, type TargetDraft } from './targetDraft';

const fmt = (n: number) => String(n);

function draft(over: Partial<TargetDraft> = {}): TargetDraft {
  return {
    title: 'Sell-through units',
    measureId: 'cst_sellthrough.units',
    direction: 'at_least',
    value: '30000',
    from: '2026-07-01',
    to: '2026-09-30',
    marginPercent: 10,
    compare: 'none',
    ...over,
  };
}

describe('prepareTarget', () => {
  it('stores the mock-up target on the existing widget definition', () => {
    const prepared = prepareTarget(draft(), 'units', fmt);
    expect(prepared.ok).toBe(true);
    if (!prepared.ok) return;
    expect(prepared.definition.query.measures).toEqual(['cst_sellthrough.units']);
    expect(prepared.definition.display?.target).toEqual({
      value: 30000,
      direction: 'at_least',
      period: { from: '2026-07-01', to: '2026-09-30' },
      risk_margin: 3000,
    });
    expect(prepared.definition.display?.kpi).toEqual({ compare: false, sparkline: true, mode: 'none' });
    expect(prepared.bands.good).toBe('At least 30000 units');
    expect(prepared.bands.risk).toBe('27000 to under 30000 units');
    expect(prepared.bands.behind).toBe('Below 27000 units');
  });

  it('omits a zero margin and records a comparison only when asked', () => {
    const prepared = prepareTarget(draft({ marginPercent: 0, compare: 'previous_period', direction: 'at_most' }), null, fmt);
    expect(prepared.ok).toBe(true);
    if (!prepared.ok) return;
    expect(prepared.definition.display?.target?.risk_margin).toBeUndefined();
    expect(prepared.definition.display?.kpi).toEqual({ compare: true, sparkline: true, mode: 'previous_period' });
    expect(prepared.bands.good).toBe('At most 30000');
    expect(prepared.bands.risk).toBe('No at-risk band');
    expect(prepared.bands.behind).toBe('Above 30000');
  });

  it('refuses an empty title, a blank target and a reversed period', () => {
    expect(prepareTarget(draft({ title: '  ' }), null, fmt)).toEqual({ ok: false, error: 'Enter a title.' });
    expect(prepareTarget(draft({ value: '' }), null, fmt)).toEqual({ ok: false, error: 'Enter a finite target.' });
    expect(prepareTarget(draft({ from: '2026-10-01' }), null, fmt)).toEqual({ ok: false, error: 'Enter a valid date range.' });
  });
});
