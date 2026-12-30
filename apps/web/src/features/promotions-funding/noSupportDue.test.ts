import { beforeEach, describe, expect, it } from 'vitest';

import { setMoneyFormat } from '@/features/settings/moneyFormat';

import { supportFromLines } from './lifecycle';
import { caseSupportNote, lineSupport, lineSupportText, nothingDue } from './noSupportDue';

const none = { ttl_support: -500, no_support_due: true, counted: { ttl_support: 0 } };
const good = { ttl_support: 1000, no_support_due: false, counted: { ttl_support: 1000 } };
const unknown = { ttl_support: -500, no_support_due: false, cost_missing: true, counted: { ttl_support: null } };

describe('support below zero', () => {
  beforeEach(() => setMoneyFormat({ locale: 'en-US', primaryCurrency: 'USD' }));

  it('counts as the API says and keeps the calculated figure beside it', () => {
    expect([none, good, unknown].map(lineSupport)).toEqual([0, 1000, null]);
    expect(lineSupportText(none, 'USD')).toMatch(/^\$0(\.0)? · No support due \(calculated -\$500(\.0)?\)$/);
    expect(supportFromLines([none, good, unknown])).toBe(1000);
  });

  it('gives no total when nothing is known, and never a zero', () => {
    expect(supportFromLines([unknown])).toBeNull();
    expect(supportFromLines([unknown, none])).toBe(0);
  });

  it('finds a case where every line has no support due', () => {
    expect(nothingDue({ no_support_due_lines: 2, line_count: 2 })).toBe(true);
    expect(nothingDue({ no_support_due_lines: 1, line_count: 2 })).toBe(false);
    expect(nothingDue({ no_support_due_lines: 0, line_count: 0 })).toBe(false);
    expect(nothingDue({})).toBe(false);
  });

  it('calls a line without a cost "Cost missing", never zero', () => {
    expect(lineSupportText(unknown, 'USD')).toBe('Cost missing');
  });

  it('does not judge a sign by itself: a company that claims the money back sees the stored figure', () => {
    const claimed = { ttl_support: -500, no_support_due: false, counted: { ttl_support: -500 } };
    expect(lineSupport(claimed)).toBe(-500);
    expect(lineSupportText(claimed, 'USD')).not.toContain('No support due');
  });

  it('says for a case on how many lines', () => {
    expect(caseSupportNote({ no_support_due_lines: 0 }, 'USD')).toBeNull();
    expect(caseSupportNote({ no_support_due_lines: 1, no_support_due_calculated: -500, line_count: 3 }, 'USD')).toMatch(
      /^No support due on 1 line \(calculated -\$500(\.0)?\)$/,
    );
    expect(caseSupportNote({ no_support_due_lines: 2, no_support_due_calculated: null, line_count: 2 }, 'USD')).toBe('No support due');
  });
});
