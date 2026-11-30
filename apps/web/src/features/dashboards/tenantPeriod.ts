/** A period taken from the tenant's saved calendar preview. No calendar is assumed here. */
export type PeriodBucket = { start?: string; end?: string };

export type CalendarPreview = {
  on?: string;
  configured_for_day?: boolean;
  year?: PeriodBucket;
  quarters?: PeriodBucket[];
};

export function calendarWasSaved(profile: { overrides_present?: string[] } | null | undefined): boolean {
  // The saved-override list, not a profile flag. A flag on the shared profile is shown on every
  // page, because that profile is already watched outside Targets.
  return Boolean(profile?.overrides_present?.includes('business_calendar'));
}

function contains(bucket: PeriodBucket | undefined, day: string): bucket is { start: string; end: string } {
  return Boolean(bucket?.start && bucket.end && bucket.start <= day && day <= bucket.end);
}

/**
 * The configured period that contains the day the server described.
 * A missing day, or a day outside every returned bucket, is not a period.
 */
export function periodContaining(preview: CalendarPreview | null | undefined): { from: string; to: string } | null {
  if (preview?.configured_for_day === false) return null;
  const on = preview?.on;
  if (!on || !/^\d{4}-\d{2}-\d{2}$/.test(on)) return null;
  const quarter = (preview?.quarters ?? []).find((bucket) => contains(bucket, on));
  if (quarter) return { from: quarter.start, to: quarter.end };
  if (contains(preview?.year, on)) return { from: preview.year.start, to: preview.year.end };
  return null;
}
