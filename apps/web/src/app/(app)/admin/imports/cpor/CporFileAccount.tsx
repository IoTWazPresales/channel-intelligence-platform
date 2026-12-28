'use client';

import { Box, Table, TableBody, TableCell, TableHead, TableRow, Typography } from '@mui/material';

import { formatCporNumber } from './CporBulkActions';
import type { CporFileAccountData, CporFileGroup, CporIgnoredCases } from './cporHistoricalSteward.config';

const GROUPS: Array<{ id: CporFileGroup; before: string; after: string }> = [
  { id: 'loaded', before: 'Loaded', after: 'Loaded' },
  { id: 'load', before: 'Ready to load', after: 'Loaded' },
  { id: 'held', before: 'Held cases', after: 'Held cases' },
  { id: 'ignored', before: 'Left out: a name was ignored', after: 'Left out: a name was ignored' },
  { id: 'file_leaves_out', before: 'Left out by the file', after: 'Left out by the file' },
  { id: 'no_case_id', before: 'No case ID', after: 'No case ID' },
  { id: 'file', before: 'Whole file', after: 'Whole file' },
];

/** Every row of the file by where it goes. The groups add up to the whole file. */
export function CporFileAccount({ account, applied = false }: { account?: CporFileAccountData; applied?: boolean }) {
  if (!account?.file) return null;
  return (
    <details data-testid="cpor-file-account">
      <summary>Where the rows of the file {applied ? 'went' : 'go'}</summary>
      <Box sx={{ overflowX: 'auto' }}>
        <Table size="small">
          <TableHead>
            <TableRow>
              <TableCell />
              {['Rows', 'Cases', 'Planned units', 'Sold units', 'Support', 'Support USD', 'Result', 'Result USD'].map((h) => (
                <TableCell key={h} align="right">{h}</TableCell>
              ))}
            </TableRow>
          </TableHead>
          <TableBody>
            {GROUPS.filter((g) => g.id === 'file' || (account[g.id]?.rows ?? 0) > 0).map((g) => {
              const sums = account[g.id]!;
              return (
                <TableRow key={g.id} sx={g.id === 'file' ? { '& td, & th': { fontWeight: 700 } } : undefined}>
                  <TableCell component="th" scope="row">{applied ? g.after : g.before}</TableCell>
                  {[sums.rows, sums.cases, sums.estimate_qty, sums.result_qty, sums.ttl_support, sums.ttl_support_usd,
                    sums.ttl_result, sums.ttl_result_usd].map((n, i) => (
                    <TableCell key={i} align="right">{formatCporNumber(n ?? 0)}</TableCell>
                  ))}
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
      </Box>
      <Typography variant="caption">A case can have rows in more than one group.</Typography>
    </details>
  );
}

/** Which cases ignored names leave out whole, and which load without some of their rows. */
export function CporIgnoredCasesNote({ ignored }: { ignored?: CporIgnoredCases }) {
  const whole = ignored?.cases_left_out ?? [];
  const partly = Object.entries(ignored?.cases_partly ?? {});
  if (!whole.length && !partly.length) return null;
  return (
    <Box data-testid="cpor-ignored-cases">
      {whole.length ? (
        <details>
          <summary>Cases not loaded because all their rows were ignored ({whole.length})</summary>
          {whole.join(', ')}
        </details>
      ) : null}
      {partly.length ? (
        <details>
          <summary>Cases without some of their rows, because a name was ignored ({partly.length})</summary>
          {partly.map(([code, rows]) => `${code} (${rows} rows)`).join(', ')}
        </details>
      ) : null}
    </Box>
  );
}
