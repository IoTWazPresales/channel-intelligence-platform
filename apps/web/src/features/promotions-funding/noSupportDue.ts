import { fmtCompact, fmtInt } from './format';

/**
 * Support below zero counts as zero. The API decides that (`services/cpor/pivot.py`) and sends what a line
 * counts for in `counted`, beside the calculated figure. Nothing on a screen judges a sign by itself.
 */
export type SupportRuleFields = {
  counted?: Partial<Record<'support_unit' | 'support_usd' | 'ttl_support' | 'ttl_support_usd' | 'ttl_result' | 'ttl_result_usd', number | null>>;
  no_support_due?: boolean;
  cost_missing?: boolean;
};

export const NO_SUPPORT_DUE = 'No support due';
export const COST_MISSING = 'Cost missing';

type Line = SupportRuleFields & { ttl_support?: number | null };

/** What the line adds to the case. */
export function lineSupport(line: Line): number | null {
  const value = line.counted ? line.counted.ttl_support : line.ttl_support;
  return value ?? null;
}

/** The line support cell: the amount that counts, and in words why it is not the calculated one. */
export function lineSupportText(line: Line, currency: string | null): string {
  if (line.no_support_due) return `${fmtCompact(0, currency)} · ${lineSupportNote(line, currency)}`;
  const value = lineSupport(line);
  if (line.cost_missing) return value == null ? COST_MISSING : `${fmtCompact(value, currency)} · ${COST_MISSING}`;
  return fmtCompact(value, currency);
}

export function lineSupportNote(line: Line, currency: string | null): string | null {
  if (line.no_support_due) {
    return line.ttl_support == null
      ? NO_SUPPORT_DUE
      : `${NO_SUPPORT_DUE} (calculated ${fmtCompact(line.ttl_support, currency)})`;
  }
  return line.cost_missing ? COST_MISSING : null;
}

/** Every line has no support due: nothing is owed, so no decision or exchange rate waits on it. The status stays. */
export function nothingDue(row: { no_support_due_lines?: number; line_count?: number | null }): boolean {
  return (row.no_support_due_lines ?? 0) > 0 && row.no_support_due_lines === row.line_count;
}

/** The same for a case or for one customer of it. Null when every line has support due. */
export function caseSupportNote(
  row: { no_support_due_lines?: number; no_support_due_calculated?: number | null; line_count?: number },
  currency: string | null | undefined,
): string | null {
  const lines = row.no_support_due_lines ?? 0;
  if (!lines) return null;
  const which = lines === row.line_count ? '' : ` on ${fmtInt(lines)} ${lines === 1 ? 'line' : 'lines'}`;
  const calculated =
    row.no_support_due_calculated == null ? '' : ` (calculated ${fmtCompact(row.no_support_due_calculated, currency ?? null)})`;
  return `${NO_SUPPORT_DUE}${which}${calculated}`;
}
