'use client';

import { Alert, Box, Table, TableBody, TableCell, TableHead, TableRow, Typography } from '@mui/material';

import { formatCporAmounts, formatCporNumber } from './CporBulkActions';
import type { CporPaymentAccountData, CporPaymentApplyResult, CporPaymentCheckGroup, CporPaymentGroup } from './cporPaymentImportApi';

const GROUPS: Array<{ id: CporPaymentGroup | CporPaymentCheckGroup; before: string; after: string }> = [
  { id: 'with_case', before: 'With a case', after: 'Loaded with a case' },
  { id: 'new_case', before: 'With a new case', after: 'Loaded with a new case' },
  { id: 'without_case', before: 'Without a case (can be linked later)', after: 'Loaded without a case (can be linked later)' },
  { id: 'to_check', before: 'Waits for you: same payment, another amount', after: 'Not loaded: same payment, another amount' },
  { id: 'not_used', before: 'Left out: you chose another amount', after: 'Left out: another amount was chosen' },
  { id: 'ignored', before: 'Left out: a name was ignored', after: 'Left out: a name was ignored' },
  { id: 'no_case_id', before: 'Left out: no case ID', after: 'Left out: no case ID' },
  { id: 'repeated', before: 'Left out: the same row twice', after: 'Left out: the same row twice' },
  { id: 'file', before: 'Whole file', after: 'Whole file' },
];

/** Every row of the file by where it goes, with the amounts per currency. */
export function CporPaymentAccount({ account, applied = false }: { account?: CporPaymentAccountData; applied?: boolean }) {
  if (!account?.file) return null;
  const currencies = Object.keys(account.file.amounts);
  return (
    <Box sx={{ overflowX: 'auto' }} data-testid="cpor-payment-file-account">
      <Typography variant="body2" sx={{ fontWeight: 600 }}>Where the rows of the file {applied ? 'went' : 'go'}</Typography>
      <Table size="small">
        <TableHead>
          <TableRow>
            <TableCell />
            {['Rows', 'Case codes', ...currencies].map((h) => <TableCell key={h} align="right">{h}</TableCell>)}
          </TableRow>
        </TableHead>
        <TableBody>
          {GROUPS.map((g) => ({ ...g, sum: account[g.id] })).map((g) => g.sum && (g.id === 'file' || g.sum.rows > 0) ? (
            <TableRow key={g.id} sx={g.id === 'file' ? { '& td, & th': { fontWeight: 700 } } : undefined}>
              <TableCell component="th" scope="row" sx={{ minWidth: 140 }}>{applied ? g.after : g.before}</TableCell>
              <TableCell align="right">{formatCporNumber(g.sum.rows)}</TableCell>
              <TableCell align="right">{formatCporNumber(g.sum.cases)}</TableCell>
              {currencies.map((c) => (
                <TableCell key={c} align="right">
                  {(g.sum?.amounts[c] ?? 0).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                </TableCell>
              ))}
            </TableRow>
          ) : null)}
        </TableBody>
      </Table>
    </Box>
  );
}

/** What the last apply did. */
export function CporPaymentApplied({ result }: { result: CporPaymentApplyResult }) {
  const { outcomes } = result;
  const notMade = Object.entries(result.new_cases_not_made ?? {});
  return (
    <Alert severity={notMade.length ? 'warning' : 'success'} data-testid="cpor-import-apply-result">
      <Typography variant="body2" data-testid="cpor-import-apply-outcomes">
        {outcomes
          ? `Last apply: ${formatCporNumber(outcomes.created)} payment(s) new in CIP, ${formatCporNumber(outcomes.updated)} updated, ` +
            `${formatCporNumber(outcomes.unchanged)} unchanged.`
          : `Last apply: ${formatCporNumber(result.upserted)} payment(s) written.`}{' '}
        {result.shell_cases_created ? `${result.shell_cases_created} new case(s) made. ` : ''}
        No case status was changed.
      </Typography>
      {result.customer_not_on_case ? (
        <Typography variant="body2">
          {formatCporNumber(result.customer_not_on_case)} payment(s) have a customer that is not on their case. They are
          loaded under their own customer.
        </Typography>
      ) : null}
      {result.without_customer ? (
        <Typography variant="body2">
          {formatCporNumber(result.without_customer)} payment(s) are loaded without a matched customer.
        </Typography>
      ) : null}
      {notMade.length ? (
        <Typography variant="body2" sx={{ overflowWrap: 'anywhere' }}>
          No new case for {notMade.length} code(s): {notMade.map(([code, why]) => `${code}: ${why}`).join(' ')}
        </Typography>
      ) : null}
      <CporPaymentAccount account={result.file_account} applied />
    </Alert>
  );
}

/** One line for the confirm dialog: what loads. */
export function describePaymentApply(account: CporPaymentAccountData): string {
  const load = (['with_case', 'new_case', 'without_case'] as const).map((g) => account[g]);
  const amounts: Record<string, number> = {};
  for (const g of load) for (const [c, n] of Object.entries(g?.amounts ?? {})) amounts[c] = (amounts[c] ?? 0) + n;
  const [withCase, newCase, without] = load.map((g) => g?.rows ?? 0) as [number, number, number];
  return `${formatCporNumber(withCase + newCase + without)} payment(s), ${formatCporAmounts(amounts)}: ` +
    `${formatCporNumber(withCase)} with a case, ${newCase ? `${formatCporNumber(newCase)} with a new case, ` : ''}` +
    `${formatCporNumber(without)} without a case.`;
}

export const paymentsToLoad = (account: CporPaymentAccountData | undefined): number =>
  account ? (account.with_case?.rows ?? 0) + (account.new_case?.rows ?? 0) + (account.without_case?.rows ?? 0) : 0;
