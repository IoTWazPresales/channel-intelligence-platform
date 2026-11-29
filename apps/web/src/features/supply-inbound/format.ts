import { formatGroupedInt } from '@/features/settings/moneyFormat';

export function fmtInt(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return '—';
  return formatGroupedInt(v);
}

export function fmtPctRatio(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return '—';
  return `${Math.round(v * 100)}%`;
}
