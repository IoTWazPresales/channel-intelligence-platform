'use client';

import { Alert, Box, MenuItem, Paper, Stack, Table, TableBody, TableCell, TableHead, TableRow, TextField, Typography } from '@mui/material';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';

import { StewardPendingButton } from '@/features/import-steward/StewardPendingButton';
import { canRunImportTemplate, useStewardWriteAccess } from '@/features/shell/stewardAccess';
import { safeDisplayError } from '@/lib/api';

import { formatCporAmounts, formatCporNumber } from './CporBulkActions';
import { useCporImporter } from './cporImporter';
import { decideCporPaymentChecks, type CporPaymentCheck } from './cporPaymentImportApi';

const WHY: Record<CporPaymentCheck['why'], string> = {
  same_numbers: 'The file has these numbers more than once',
  other_amount: 'CIP has this payment with another amount',
  not_sure: 'It can be a payment that CIP has already',
};

const money = (p: { amount: number | null; currency_code: string | null }) =>
  formatCporAmounts({ [p.currency_code ?? '']: p.amount ?? 0 }).trim();

/**
 * Payments that CIP, or the file itself, has with the same numbers and another amount. They are not
 * loaded and nothing changes until a person says which amount counts.
 */
export function CporPaymentChecks({
  importJobId,
  checks,
  revision,
  busy = false,
}: {
  importJobId: number;
  checks: CporPaymentCheck[];
  revision?: string;
  busy?: boolean;
}) {
  const qc = useQueryClient();
  const { steward } = useCporImporter();
  const mayDecide = canRunImportTemplate(useStewardWriteAccess(), 'cpor_payment_evidence');
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const save = useMutation({
    mutationFn: () => decideCporPaymentChecks(importJobId, revision, chosen),
    onSuccess: () => setAnswers({}),
    // After a refusal too: the list is then an old one.
    onSettled: () => qc.invalidateQueries({ queryKey: steward.summaryQueryKey(importJobId) }),
  });
  const chosen = checks
    .filter((c) => answers[c.group] && answers[c.group] !== c.decided?.choice)
    .map((c) => ({ group: c.group, choice: answers[c.group] }));
  if (!checks.length) return null;
  const waiting = checks.filter((c) => !c.decided).length;
  return (
    <Paper variant="outlined" sx={{ p: 1.5, my: 1 }} data-testid="cpor-payment-checks">
      <Typography variant="subtitle2">Same payment, another amount ({formatCporNumber(checks.length)})</Typography>
      <Typography variant="body2" color="text.secondary">
        {waiting
          ? `${formatCporNumber(waiting)} wait for you. They are not loaded, and CIP keeps what it has until you choose.`
          : 'All of them are answered. You can still change an answer before you apply.'}
      </Typography>
      {save.isError ? <Alert severity="error" sx={{ mt: 1 }}>{safeDisplayError(save.error)}</Alert> : null}
      <Box sx={{ overflow: 'auto', maxHeight: 420, mt: 1 }}>
        <Table size="small" stickyHeader aria-label="Payments to check">
          <TableHead>
            <TableRow>
              {['Case code', 'Application · deduction', 'In CIP', 'In the file', 'What is right'].map((h) => (
                <TableCell key={h}>{h}</TableCell>
              ))}
            </TableRow>
          </TableHead>
          <TableBody>
            {checks.map((c) => (
              <TableRow key={c.group}>
                <TableCell sx={{ overflowWrap: 'anywhere' }}>
                  {c.external_case_code}
                  <Typography variant="caption" component="div" color="text.secondary">{WHY[c.why]}</Typography>
                </TableCell>
                <TableCell>{[c.application_no, c.deduction_no].filter(Boolean).join(' · ') || '—'}</TableCell>
                <TableCell>
                  {c.stored.map((s) => <div key={s.id}>{[money(s), s.payment_status].filter(Boolean).join(' · ')}</div>)}
                  {c.stored.length ? null : '—'}
                </TableCell>
                <TableCell>
                  {c.rows.map((r) => (
                    <div key={r.line_id}>
                      {[money(r), `row ${r.row_number}`, r.payment_status, r.customer].filter(Boolean).join(' · ')}
                    </div>
                  ))}
                </TableCell>
                <TableCell sx={{ minWidth: 260 }}>
                  <TextField
                    select
                    fullWidth
                    size="small"
                    label={`Answer for ${c.external_case_code}`}
                    value={answers[c.group] ?? c.decided?.choice ?? ''}
                    disabled={!mayDecide || busy || save.isPending}
                    onChange={(e) => setAnswers((prev) => ({ ...prev, [c.group]: e.target.value }))}
                    helperText={c.decided
                      ? `Answered by ${c.decided.by ?? 'unknown'}, ${c.decided.at.slice(0, 10)}`
                      : undefined}
                  >
                    {c.options.map((o) => (
                      <MenuItem key={o.value} value={o.value} sx={{ whiteSpace: 'normal' }}>{o.label}</MenuItem>
                    ))}
                  </TextField>
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </Box>
      <Stack direction="row" justifyContent="flex-end" sx={{ mt: 1 }}>
        <StewardPendingButton
          variant="contained"
          size="small"
          pending={save.isPending}
          pendingLabel="Saving…"
          disabled={!mayDecide || busy || !chosen.length}
          onClick={() => save.mutate()}
          data-testid="cpor-payment-checks-save"
        >
          Save {formatCporNumber(chosen.length)} answer(s)
        </StewardPendingButton>
      </Stack>
    </Paper>
  );
}
