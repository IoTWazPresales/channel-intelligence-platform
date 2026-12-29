'use client';

import DownloadIcon from '@mui/icons-material/Download';
import { Button } from '@mui/material';

import { guardFormulaText } from '@/lib/csvFormulaGuard';

import type { CporEntityTabId, CporHistoricalCandidate } from './cporHistoricalSteward.config';

type Row = Pick<
  CporHistoricalCandidate,
  'token' | 'row_count' | 'total_units' | 'total_reported_value' | 'plan_class' | 'case_codes' | 'amounts'
>;

const cell = (v: string | number | null | undefined) =>
  typeof v === 'number' ? String(v) : `"${guardFormulaText(v ?? '').replace(/"/g, '""')}"`;

/** Payments: one amount column per currency. */
function paymentNamesCsv(rows: readonly Row[]): string {
  const currencies = [...new Set(rows.flatMap((r) => Object.keys(r.amounts ?? {})))].sort();
  return [
    ['Name', 'Rows', ...currencies.map((c) => `Amount ${c}`), 'Plan class', 'Cases'].map(cell).join(','),
    ...rows.map((r) =>
      [r.token, r.row_count, ...currencies.map((c) => r.amounts?.[c]), r.plan_class, (r.case_codes ?? []).join('; ')]
        .map(cell)
        .join(',')
    ),
  ].join('\r\n');
}

export function cporNamesCsv(rows: readonly Row[]): string {
  if (rows.some((r) => r.amounts)) return paymentNamesCsv(rows);
  return [
    'Name,Rows,Units,Value,Plan class,Cases',
    ...rows.map((r) =>
      [r.token, r.row_count, r.total_units, r.total_reported_value, r.plan_class, (r.case_codes ?? []).join('; ')]
        .map(cell)
        .join(',')
    ),
  ].join('\r\n');
}

/** The open names as a file, to ask someone else about them. */
export function CporNamesExport({ entity, rows }: { entity: CporEntityTabId; rows: readonly Row[] }) {
  if (!rows.length) return null;
  return (
    <Button
      size="small"
      variant="outlined"
      startIcon={<DownloadIcon fontSize="small" />}
      data-testid="cpor-names-export"
      onClick={() => {
        const url = URL.createObjectURL(new Blob(['\uFEFF', cporNamesCsv(rows)], { type: 'text/csv;charset=utf-8' }));
        const a = document.createElement('a');
        a.href = url;
        a.download = `${rows[0]!.amounts ? 'cpor-payments' : 'cpor'}-open-${entity}s.csv`;
        a.click();
        URL.revokeObjectURL(url);
      }}
    >
      CSV
    </Button>
  );
}
