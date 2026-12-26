/**
 * Words and figures for the planned reservation. The API calculates it; nothing here does.
 *
 * A partial reservation is too low by definition, so it always carries what it covers and never gives a
 * remaining amount, a percentage or a funding gap. A missing one is `null` with its reasons, never zero.
 */

export type ReservationStatus = 'ok' | 'partial' | 'not_configured' | 'no_lineup' | 'typed';

type NamedGap = { id: number; name: string; items: number };

export type ReservationCoverage = {
  status: ReservationStatus;
  items_total: number;
  items_used: number;
  units_total: number;
  units_used: number;
  limit_reached?: boolean;
  skipped: { reason: string; items: number; units: number }[];
  missing_customer_terms?: NamedGap[];
  missing_distributor_terms?: NamedGap[];
  /** Items per source of their distributor, used or not. */
  distributor_sources?: Partial<Record<'lineup' | 'shipped_product' | 'shipped_customer', number>>;
  differing_distributors?: { items: number; distributors: { id: number; name: string | null; margin_pct: number }[] }[];
};

export type BudgetPosition = {
  period_label?: string | null;
  tracks?: {
    money?: {
      planned_reservation_usd?: number | null;
      drawn_cpor_usd?: number | null;
      remaining_usd?: number | null;
      status?: string;
    };
  };
  cpor_data_available?: boolean;
  reservation_status?: ReservationStatus;
  reservation_coverage?: ReservationCoverage | null;
};

const REASON: Record<string, string> = {
  zero_quantity: 'have no planned units',
  missing_sku_assumption: 'have no SKU assumption',
  missing_srp: 'have no line-up SRP',
  no_customer: 'have no customer',
  missing_customer_terms: 'need customer terms',
  no_distributor_found: 'have no distributor on the line-up or in shipments',
  distributor_margins_differ: 'have distributors with different margins',
  missing_distributor_terms: 'need distributor terms',
  inputs_not_calculable: 'have inputs that cannot be calculated',
};

/** "2026-04-15" -> "2026Q2", the label line-ups use. */
export function quarterOf(isoDate: string): string {
  const [year, month] = isoDate.split('-').map(Number);
  return `${year}Q${Math.floor((month - 1) / 3) + 1}`;
}

export function budgetPositionUrl(period: string): string {
  return `/api/v1/lineup/budget-position?period_label=${encodeURIComponent(period)}`;
}

export function budgetPositionKey(period: string): readonly unknown[] {
  return ['lineup', 'budget-position', period];
}

function names(rows: NamedGap[] | undefined): string {
  return (rows ?? []).map((row) => row.name).join(', ');
}

/** Where each item's distributor came from. */
export function distributorSourceText(coverage: ReservationCoverage | null | undefined): string {
  const from = coverage?.distributor_sources;
  const parts = [
    from?.lineup ? `the line-up for ${from.lineup}` : '',
    from?.shipped_product ? `shipments of the product for ${from.shipped_product}` : '',
    from?.shipped_customer ? `shipments to the customer in the last 12 months for ${from.shipped_customer}` : '',
  ].filter(Boolean);
  return parts.length ? `Distributor taken from ${parts.join(', ')}.` : '';
}

/** Items skipped because their product has no SKU assumption. */
export function missingSkuItems(coverage: ReservationCoverage | null | undefined): number {
  return coverage?.skipped.find((row) => row.reason === 'missing_sku_assumption')?.items ?? 0;
}

/** The Costs page, ready to download that quarter's products without a SKU assumption. */
export function skuGapsHref(period: string): string {
  return `/costs?quarter=${encodeURIComponent(period)}`;
}

/** Why items were left out, most items first. */
export function skippedText(coverage: ReservationCoverage | null | undefined): string {
  if (!coverage) return '';
  const parts = [...coverage.skipped]
    .sort((a, b) => b.items - a.items)
    .map((row) => `${row.items} ${REASON[row.reason] ?? row.reason.replaceAll('_', ' ')}`);
  const customers = names(coverage.missing_customer_terms);
  const distributors = names(coverage.missing_distributor_terms);
  const differ = (coverage.differing_distributors ?? []).map(
    (row) =>
      `Different margins for ${row.items}: ${row.distributors
        .map((d) => `${d.name ?? d.id} ${Number((d.margin_pct * 100).toFixed(2))}%`)
        .join(', ')}.`,
  );
  return [
    parts.length ? `${parts.join('; ')}.` : '',
    customers ? `No terms for ${customers}.` : '',
    distributors ? `No terms for ${distributors}.` : '',
    ...differ,
    coverage.limit_reached ? 'The line-up is longer than the read limit.' : '',
  ]
    .filter(Boolean)
    .join(' ');
}

/** One line: what the reservation is, or why there is none. */
export function reservationText(
  status: ReservationStatus | undefined,
  coverage: ReservationCoverage | null | undefined,
  period: string,
): string {
  switch (status) {
    case 'ok':
      return `Covers all ${coverage?.items_total ?? 0} line-up items for ${period}. ${distributorSourceText(coverage)}`.trim();
    case 'partial':
      return `Partial: covers ${coverage?.items_used ?? 0} of ${coverage?.items_total ?? 0} line-up items for ${period}. ${skippedText(coverage)} ${distributorSourceText(coverage)}`.trim();
    case 'typed':
      return 'Planned support typed for this plan.';
    case 'no_lineup':
      return `No line-up for ${period}.`;
    case 'not_configured':
      return `None of the ${coverage?.items_total ?? 0} line-up items for ${period} can be calculated yet. ${skippedText(coverage)} ${distributorSourceText(coverage)}`.trim();
    default:
      return 'The reservation was not returned.';
  }
}

export type BudgetUse = {
  period: string;
  status: ReservationStatus | undefined;
  /** USD. `null` when nothing could be calculated. */
  planned: number | null;
  /** USD drawn above a full reservation; `null` when no fair comparison exists. */
  gap: number | null;
  /** Percent of a full reservation drawn; `null` when no fair comparison exists. */
  pct: number | null;
  text: string;
  /** Items that only need a SKU assumption first. */
  missingSku: number;
};

export function budgetUse(data: BudgetPosition | undefined, period: string): BudgetUse {
  const status = data?.reservation_status;
  const money = data?.tracks?.money;
  const planned = money?.planned_reservation_usd ?? null;
  const drawn = data?.cpor_data_available === false ? null : (money?.drawn_cpor_usd ?? null);
  const comparable = status === 'ok' && planned != null && planned > 0 && drawn != null;
  return {
    period,
    status,
    planned,
    gap: comparable ? Math.max(0, drawn - planned) : null,
    pct: comparable ? Math.round((drawn / planned) * 100) : null,
    text: reservationText(status, data?.reservation_coverage, period),
    missingSku: missingSkuItems(data?.reservation_coverage),
  };
}
