import { formatLocalMoney } from '@/features/cpor/fxDisplay';

/**
 * Compact money. A missing currency is the number only — never an assumed code.
 * ZAR and USD use their narrow symbols when that ISO code is passed in.
 * Amounts under 1 000 keep the en-ZA grouping this compact form already used.
 */
export function fmtCompact(amount: number | null | undefined, currency?: string | null): string {
  if (amount == null || Number.isNaN(amount)) return '—';
  const abs = Math.abs(amount);
  const sign = amount < 0 ? '-' : '';
  const body =
    abs >= 1_000_000
      ? `${(abs / 1_000_000).toFixed(1)}m`
      : abs >= 1_000
        ? `${Math.round(abs / 1_000)}k`
        : `${Math.round(abs).toLocaleString('en-ZA')}`;
  const code = (currency ?? '').trim().toUpperCase();
  const prefix = code === 'ZAR' ? 'R' : code === 'USD' ? '$' : code ? `${code} ` : '';
  return `${sign}${prefix}${body}`;
}

export function fmtInt(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return '—';
  return Math.round(v).toLocaleString('en-ZA');
}

export function fmtMoney(amount: number | null | undefined, currency?: string | null): string {
  return formatLocalMoney(amount, currency);
}

export function fmtPct(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return '—';
  const pct = Math.abs(v) <= 1 ? v * 100 : v;
  return `${Math.round(pct)}%`;
}
