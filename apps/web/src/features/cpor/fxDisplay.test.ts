import { beforeEach, describe, expect, it } from 'vitest';

import { setMoneyFormat } from '@/features/settings/moneyFormat';

import {
  buildFxMoneyDisplay,
  buildSettleReadinessChips,
  buildUsdBasisLine,
  formatDualMoneyLine,
  formatGridMoney,
  formatLocalMoney,
  isFxDeclared,
  usdAtBookedRate,
} from './fxDisplay';

describe('isFxDeclared', () => {
  it('returns false when missing_roe is true', () => {
    expect(isFxDeclared(18, true)).toBe(false);
  });

  it('returns false when roe is null, zero, or negative', () => {
    expect(isFxDeclared(null)).toBe(false);
    expect(isFxDeclared(0)).toBe(false);
    expect(isFxDeclared(-1.5)).toBe(false);
  });

  it('returns true for positive roe', () => {
    expect(isFxDeclared(18)).toBe(true);
  });
});

describe('formatLocalMoney', () => {
  beforeEach(() => setMoneyFormat({ locale: 'en-ZA', primaryCurrency: 'ZAR' }));

  it('formats ZAR with the tenant locale', () => {
    expect(formatLocalMoney(1616231.52, 'ZAR')).toBe(
      new Intl.NumberFormat('en-ZA', {
        style: 'currency',
        currency: 'ZAR',
        currencyDisplay: 'narrowSymbol',
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
      }).format(1616231.52),
    );
  });

  it('formats USD with the tenant locale', () => {
    expect(formatLocalMoney(100, 'USD')).toBe(
      new Intl.NumberFormat('en-ZA', {
        style: 'currency',
        currency: 'USD',
        currencyDisplay: 'narrowSymbol',
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
      }).format(100),
    );
  });

  it('does not invent ZAR when the currency is missing', () => {
    expect(formatLocalMoney(100, null)).not.toMatch(/R|ZAR/);
    expect(formatLocalMoney(100, null)).not.toBe('—');
  });
});

describe('buildUsdBasisLine', () => {
  beforeEach(() => setMoneyFormat({ locale: 'en-ZA', primaryCurrency: 'ZAR' }));

  it('states the tenant primary currency when FX is declared', () => {
    const line = buildUsdBasisLine(18, 89790.64);
    expect(line).toContain('declared case rate ZAR 18.00');
    expect(line).not.toContain('declared case rate ZAR 18.00 ZAR');
  });

  it('returns null when FX undeclared', () => {
    expect(buildUsdBasisLine(null, 89790.64, true)).toBeNull();
    expect(buildUsdBasisLine(0, 89790.64, false)).toBeNull();
    expect(buildUsdBasisLine(-2, 89790.64, false)).toBeNull();
  });
});

describe('buildFxMoneyDisplay', () => {
  it('withholds USD basis on list/anchor path when ROE is zero or negative', () => {
    for (const roe of [0, -1.5]) {
      const fx = buildFxMoneyDisplay({
        currencyCode: 'ZAR',
        roeSnapshot: roe,
        missingRoe: true,
        localAmount: 100,
        usdAmount: 50,
      });
      expect(fx.fxUndeclared).toBe(true);
      expect(fx.usdBasisLine).toBeNull();
    }
  });
});

function tenantMoney(amount: number, currency: string): string {
  return new Intl.NumberFormat('en-ZA', {
    style: 'currency',
    currency,
    currencyDisplay: 'narrowSymbol',
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(amount);
}

describe('formatGridMoney', () => {
  beforeEach(() => setMoneyFormat({ locale: 'en-ZA', primaryCurrency: 'ZAR' }));
  it('does not show USD amount when FX undeclared', () => {
    expect(
      formatGridMoney(1234.56, 'usd', { roeSnapshot: null, missingRoe: true }),
    ).toBe('FX undeclared');
  });

  it('shows FX undeclared for null USD amount when ROE is missing', () => {
    expect(
      formatGridMoney(null, 'usd', { roeSnapshot: null, missingRoe: true }),
    ).toBe('FX undeclared');
  });

  it('shows FX undeclared for zero or negative ROE on list USD column', () => {
    expect(formatGridMoney(100, 'usd', { roeSnapshot: 0, missingRoe: true })).toBe('FX undeclared');
    expect(formatGridMoney(100, 'usd', { roeSnapshot: -2, missingRoe: true })).toBe('FX undeclared');
    expect(formatGridMoney(null, 'usd', { roeSnapshot: 0, missingRoe: true })).toBe('FX undeclared');
  });

  it('shows dash for null USD amount when FX is declared', () => {
    expect(formatGridMoney(null, 'usd', { roeSnapshot: 18 })).toBe('—');
  });

  it('shows USD with symbol when FX declared', () => {
    expect(formatGridMoney(1234.56, 'usd', { roeSnapshot: 18 })).toBe(tenantMoney(1234.56, 'USD'));
  });
});

describe('usdAtBookedRate / formatDualMoneyLine', () => {
  beforeEach(() => setMoneyFormat({ locale: 'en-ZA', primaryCurrency: 'ZAR' }));
  it('does not invent USD when unbooked', () => {
    expect(usdAtBookedRate(1878, null, true)).toBeNull();
    expect(formatDualMoneyLine(1878, { currencyCode: 'ZAR', roeSnapshot: null, missingRoe: true })).toEqual({
      local: formatLocalMoney(1878, 'ZAR'),
      usdLine: 'unbooked — no USD equivalent',
      booked: false,
    });
  });

  it('pairs stored ZAR with booked-rate USD and does not use a live quote', () => {
    expect(usdAtBookedRate(1878, 18.78)).toBeCloseTo(100, 6);
    const dual = formatDualMoneyLine(1878, { currencyCode: 'ZAR', roeSnapshot: 18.78 });
    expect(dual.booked).toBe(true);
    expect(dual.local).toBe(tenantMoney(1878, 'ZAR'));
    expect(dual.usdLine.startsWith(tenantMoney(1878 / 18.78, 'USD'))).toBe(true);
    expect(dual.usdLine).toContain('at booked 18.78');
  });

  it('does not label a booked case with a null amount as unbooked', () => {
    const dual = formatDualMoneyLine(null, { currencyCode: 'ZAR', roeSnapshot: 18.78 });
    expect(dual.booked).toBe(true);
    expect(dual.local).toBe('—');
    expect(dual.usdLine).toBe('—');
  });
});

describe('buildSettleReadinessChips', () => {
  it('marks evidence fail when zero rows', () => {
    const chips = buildSettleReadinessChips({
      fx_declared: true,
      roe_snapshot: 18,
      open_assumption_count: 0,
      claim_evidence_count: 0,
    });
    expect(chips.find((c) => c.key === 'evidence')?.tone).toBe('fail');
    expect(chips.find((c) => c.key === 'evidence')?.label).toBe('No claim files · not source-attested');
  });

  it('labels source-attested as weaker evidence, not zero claim rows', () => {
    const chips = buildSettleReadinessChips({
      fx_declared: true,
      roe_snapshot: 18,
      open_assumption_count: 0,
      claim_evidence_count: 0,
      evidence_basis: 'source_attested',
    });
    expect(chips.find((c) => c.key === 'evidence')?.tone).toBe('open');
    expect(chips.find((c) => c.key === 'evidence')?.label).toMatch(/Source attested/i);
  });

  it('labels FX rate-without-mode as mode not declared', () => {
    const chips = buildSettleReadinessChips({
      fx_declared: true,
      roe_snapshot: 16.5,
      fx_mode: null,
      fx_mode_declared: false,
      fx_settle_allowed: false,
      open_assumption_count: 0,
      claim_evidence_count: 1,
    });
    expect(chips.find((c) => c.key === 'fx')?.label).toBe('FX rate 16.50 · mode not declared');
    expect(chips.find((c) => c.key === 'fx')?.tone).toBe('open');
  });

  it('keeps FX declared when mode is booked', () => {
    const chips = buildSettleReadinessChips({
      fx_declared: true,
      roe_snapshot: 18.78,
      fx_mode: 'booked',
      fx_mode_declared: true,
      fx_settle_allowed: true,
      fx_basis_line: 'FX basis: booked · ROE ZAR 18.78/USD',
      open_assumption_count: 0,
      claim_evidence_count: 1,
    });
    expect(chips.find((c) => c.key === 'fx')?.label).toMatch(/booked/);
    expect(chips.find((c) => c.key === 'fx')?.tone).toBe('pass');
  });

  it('marks assumptions open when count > 0', () => {
    const chips = buildSettleReadinessChips({
      fx_declared: false,
      roe_snapshot: null,
      open_assumption_count: 2,
      claim_evidence_count: 5,
    });
    expect(chips.find((c) => c.key === 'fx')?.label).toBe('FX undeclared');
    expect(chips.find((c) => c.key === 'assumptions')?.tone).toBe('open');
  });
});
