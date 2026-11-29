import { beforeEach, describe, expect, it } from 'vitest';

import { formatMoneyAmount, setMoneyFormat } from '@/features/settings/moneyFormat';

import { fmtCompact } from './format';

function intlCompact(amount: number, currency: string, locale: string): string {
  return new Intl.NumberFormat(locale, {
    style: 'currency',
    currency,
    currencyDisplay: 'narrowSymbol',
    notation: 'compact',
    compactDisplay: 'short',
    minimumFractionDigits: 0,
    maximumFractionDigits: 1,
  }).format(amount);
}

describe('fmtCompact (I1 display grain)', () => {
  beforeEach(() => setMoneyFormat({ locale: 'en-ZA', primaryCurrency: 'ZAR' }));

  it('uses the tenant locale currency format, not a fixed R or k', () => {
    expect(fmtCompact(368_640, 'ZAR')).toBe(intlCompact(368_640, 'ZAR', 'en-ZA'));
    expect(fmtCompact(486_400, 'ZAR')).toBe(intlCompact(486_400, 'ZAR', 'en-ZA'));
    expect(fmtCompact(368_640, 'ZAR')).not.toBe(fmtCompact(486_400, 'ZAR'));
    expect(fmtCompact(368_640, 'ZAR')).toBe(formatMoneyAmount(368_640, 'ZAR', { compact: true, digits: 1 }));
  });

  it('does not invent a currency when the code is missing', () => {
    const text = fmtCompact(1_200_000, null);
    expect(text).not.toMatch(/R|ZAR|\$/);
    expect(text).not.toBe('—');
  });

  it('does not invent a locale symbol when the locale is unset', () => {
    setMoneyFormat({ locale: null, primaryCurrency: null });
    expect(fmtCompact(1_200_000, 'ZAR')).toBe('ZAR 1200000');
    expect(fmtCompact(1_200_000, null)).toBe('1200000');
    expect(fmtCompact(486, null)).not.toMatch(/en-ZA|R|\$/);
  });
});
