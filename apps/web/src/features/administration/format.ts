import { formatGroupedInt } from '@/features/settings/moneyFormat';

export function fmtInt(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return '—';
  return formatGroupedInt(v);
}
