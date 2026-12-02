import { formatGroupedInt, formatMoneyAmount } from '@/features/settings/moneyFormat';

/**
 * Compact money. A missing currency is the number only.
 * The symbol and grouping come from the tenant formatting locale via Intl.
 */
export function fmtCompact(amount: number | null | undefined, currency?: string | null): string {
  if (amount == null || Number.isNaN(amount)) return '—';
  return formatMoneyAmount(amount, currency, { compact: true, digits: 1 });
}

export function fmtInt(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return '—';
  return formatGroupedInt(v);
}

export function fmtMoney(amount: number | null | undefined, currency?: string | null): string {
  return formatMoneyAmount(amount, currency, { digits: 2 });
}

export function fmtPct(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return '—';
  const pct = Math.abs(v) <= 1 ? v * 100 : v;
  return `${Math.round(pct)}%`;
}
