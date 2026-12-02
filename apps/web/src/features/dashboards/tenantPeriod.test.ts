import { describe, expect, it } from 'vitest';

import { calendarWasSaved, periodContaining } from './tenantPeriod';

describe('tenant period', () => {
  it('is saved only when the profile lists a business calendar', () => {
    expect(calendarWasSaved(undefined)).toBe(false);
    expect(calendarWasSaved({ overrides_present: [] })).toBe(false);
    expect(calendarWasSaved({ overrides_present: ['business_calendar'] })).toBe(true);
  });

  it('uses the quarter that contains the server day, then the year', () => {
    expect(
      periodContaining({
        on: '2026-08-15',
        quarters: [
          { start: '2026-05-01', end: '2026-07-31' },
          { start: '2026-08-01', end: '2026-10-31' },
        ],
        year: { start: '2026-05-01', end: '2027-04-30' },
      }),
    ).toEqual({ from: '2026-08-01', to: '2026-10-31' });
    expect(periodContaining({ on: '2026-11-02', year: { start: '2026-05-01', end: '2027-04-30' } })).toEqual({
      from: '2026-05-01',
      to: '2027-04-30',
    });
  });

  it('does not use a fallback period when the reporting day is outside the saved calendar', () => {
    expect(
      periodContaining({
        on: '2026-08-15',
        configured_for_day: false,
        quarters: [{ start: '2026-07-01', end: '2026-09-30' }],
      }),
    ).toBeNull();
  });

  it('does not invent a period when the server did not name a day', () => {
    expect(periodContaining({ quarters: [{ start: '2026-01-01', end: '2026-03-31' }] })).toBeNull();
    expect(periodContaining({ on: '2026-08-15', quarters: [], year: { start: '2026-01-01', end: '2026-06-30' } })).toBeNull();
  });
});
