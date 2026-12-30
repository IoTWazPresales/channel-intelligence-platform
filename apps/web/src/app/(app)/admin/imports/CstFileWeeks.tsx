'use client';

import { Paper, Table, TableBody, TableCell, TableHead, TableRow, Typography } from '@mui/material';
import { useQuery } from '@tanstack/react-query';

import { apiGet } from '@/lib/api';

/** One week (or month) the file holds. ``units``/``stock`` null: no row of it reports that figure. */
export type CstFileWeek = {
  grain: 'week' | 'month' | 'none';
  start: string | null;
  week: number | null;
  year: number | null;
  rows: number;
  units: number | null;
  stock: number | null;
};

function periodLabel(w: CstFileWeek): string {
  if (w.start == null) return 'No date';
  if (w.grain === 'month') return `Month ${w.start.slice(0, 7)}`;
  return w.week == null ? `Week from ${w.start}` : `Week ${w.week}, ${w.year ?? ''} (from ${w.start})`;
}

const figure = (n: number | null) => (n == null ? 'Not reported' : n.toLocaleString());

/** The Apply step says which weeks the file holds, with the units of each. */
export function CstFileWeeks({ importJobId }: { importJobId: number }) {
  const { data } = useQuery({
    queryKey: ['imports', 'cst-file-weeks', importJobId],
    queryFn: ({ signal }) =>
      apiGet<{ weeks: CstFileWeek[] }>(`/api/v1/imports/jobs/${importJobId}/cst-file-weeks`, { signal }),
    staleTime: 60_000,
    refetchOnWindowFocus: false,
  });
  const weeks = data?.weeks ?? [];
  if (!weeks.length) return null;
  return (
    <Paper variant="outlined" sx={{ p: 1.5, maxHeight: 320, overflow: 'auto' }} data-testid="cst-file-weeks">
      <Typography variant="subtitle2">Weeks in this file ({weeks.length.toLocaleString()})</Typography>
      <Typography variant="caption" color="text.secondary">
        Every row the file holds, matched or not.
      </Typography>
      <Table size="small" aria-label="Weeks in this file">
        <TableHead>
          <TableRow>
            <TableCell>Week</TableCell>
            <TableCell align="right">Rows</TableCell>
            <TableCell align="right">Units</TableCell>
            <TableCell align="right">Stock</TableCell>
          </TableRow>
        </TableHead>
        <TableBody>
          {weeks.map((w) => (
            <TableRow key={`${w.grain}-${w.start}`}>
              <TableCell>{periodLabel(w)}</TableCell>
              <TableCell align="right">{w.rows.toLocaleString()}</TableCell>
              <TableCell align="right">{figure(w.units)}</TableCell>
              <TableCell align="right">{figure(w.stock)}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </Paper>
  );
}
