'use client';

import {
  Alert,
  Box,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableRow,
  TextField,
  Typography,
} from '@mui/material';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';

import { invalidateAfterCaseWrite } from '@/features/promotions-funding/calendarClashKeys';
import { fmtInt, fmtMoney } from '@/features/promotions-funding/format';
import { caseSupportNote, lineSupportNote } from '@/features/promotions-funding/noSupportDue';
import { customerNames, type TimelineCase } from '@/features/promotions-funding/plannerLayout/timelineModel';
import type { CaseCustomerShare, CporCaseLine, CporVoidedLine } from '@/features/promotions-funding/types';
import { userFacingError } from '@/features/workbench-ui/TenantConfigNotice';
import { Panel } from '@/features/workbench-ui/Panel';
import { apiPost } from '@/lib/api';

/** The customers of a case in a narrow grid cell: how many more there are is never cut off, all names are on hover. */
export function CaseCustomerCell({ row }: { row?: TimelineCase }) {
  const names = row ? customerNames(row) : [];
  if (names.length < 2) return <>{names[0] ?? ''}</>;
  return (
    <Box component="span" title={names.join(', ')} sx={{ display: 'flex', gap: 0.75, minWidth: 0 }}>
      <Box component="span" sx={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{names[0]}</Box>
      <Box component="span" aria-label={`and ${names.slice(1).join(', ')}`} sx={{ flexShrink: 0, fontWeight: 600 }}>+{names.length - 1}</Box>
    </Box>
  );
}

/** Every customer of a case with its part of it. Shown only when there is more than one. */
export function CaseCustomersPanel({ customers, currency }: { customers?: CaseCustomerShare[]; currency: string | null }) {
  if (!customers || customers.length < 2) return null;
  const sum = (pick: (c: CaseCustomerShare) => number | null) => customers.reduce((n, c) => n + (pick(c) ?? 0), 0);
  const rows = [
    ...customers.map((c) => ({
      key: String(c.customer_id), name: c.customer_name ?? '—', lines: c.line_count, planned: c.estimate_qty ?? 0,
      result: c.result_qty, support: c.ttl_support_zar, amount: c.ttl_result, note: caseSupportNote(c, currency),
    })),
    {
      key: 'case', name: 'Whole case', lines: sum((c) => c.line_count), planned: sum((c) => c.estimate_qty),
      result: sum((c) => c.result_qty), support: sum((c) => c.ttl_support_zar), amount: sum((c) => c.ttl_result), note: null,
    },
  ];
  return (
    <Panel title={`Customers on this case (${customers.length})`} subtitle="One case. Each line belongs to one customer." flush>
      <Box sx={{ overflowX: 'auto' }} data-testid="case-customers" tabIndex={0} role="group" aria-label="Customers on this case">
        <Table size="small">
          <TableHead>
            <TableRow>
              <TableCell>Customer</TableCell>
              {['Lines', 'Planned units', 'Sold units', 'Planned support', 'Support on sold units'].map((h) => (
                <TableCell key={h} align="right">{h}</TableCell>
              ))}
            </TableRow>
          </TableHead>
          <TableBody>
            {rows.map((r) => (
              <TableRow key={r.key} sx={r.key === 'case' ? { '& td, & th': { fontWeight: 700 } } : undefined}>
                <TableCell component="th" scope="row">{r.name}</TableCell>
                <TableCell align="right">{fmtInt(r.lines)}</TableCell>
                <TableCell align="right">{fmtInt(r.planned)}</TableCell>
                <TableCell align="right">{r.result == null ? '—' : fmtInt(r.result)}</TableCell>
                <TableCell align="right">
                  {fmtMoney(r.support, currency)}
                  {r.note ? <Typography variant="caption" color="text.secondary" component="div">{r.note}</Typography> : null}
                </TableCell>
                <TableCell align="right">{fmtMoney(r.amount, currency)}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </Box>
    </Panel>
  );
}

function useLineWrite(caseId: number, onDone: () => void) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ lineId, action, reason }: { lineId: number; action: 'void' | 'restore'; reason?: string }) =>
      apiPost(`/api/v1/cpor/cases/${caseId}/lines/${lineId}/${action}`, reason ? { reason } : {}),
    onSuccess: async () => {
      onDone();
      await qc.invalidateQueries({ queryKey: ['cpor'] });
      await invalidateAfterCaseWrite(qc);
    },
  });
}

/** Voided lines stay on the case with who, when and why. They count nowhere. */
export function VoidedLinesPanel({
  caseId,
  lines,
  currency,
  canRestore,
  showCustomer,
}: {
  caseId: number;
  lines?: CporVoidedLine[];
  currency: string | null;
  canRestore: boolean;
  showCustomer: boolean;
}) {
  const restore = useLineWrite(caseId, () => undefined);
  if (!lines?.length) return null;
  return (
    <Panel title={`Voided lines (${lines.length})`} subtitle="These lines do not count in any total. They can be restored.">
      <Stack spacing={1.5} data-testid="case-voided-lines">
        {restore.isError ? <Alert severity="error">{userFacingError(restore.error)}</Alert> : null}
        {lines.map((l) => (
          <Stack
            key={l.id}
            direction={{ xs: 'column', sm: 'row' }}
            spacing={1}
            justifyContent="space-between"
            alignItems={{ sm: 'center' }}
            data-testid={`voided-line-${l.id}`}
          >
            <Box sx={{ minWidth: 0 }}>
              <Typography variant="body2">
                {l.product_name ?? l.product_sku ?? `Line ${l.id}`}
                {showCustomer && l.customer_name ? ` · ${l.customer_name}` : ''} · {fmtInt(l.estimate_qty)} units ·{' '}
                {[fmtMoney(l.ttl_support, currency), lineSupportNote({ ...l, ttl_support: null }, currency)].filter(Boolean).join(' · ')}
              </Typography>
              <Typography variant="caption" color="text.secondary" sx={{ overflowWrap: 'anywhere' }}>
                Voided by {l.voided_by ?? '—'}
                {l.voided_at ? ` on ${l.voided_at.slice(0, 16).replace('T', ' ')} UTC` : ''}: {l.void_reason}
              </Typography>
            </Box>
            {canRestore ? (
              <Button
                size="small"
                variant="outlined"
                sx={{ flexShrink: 0, alignSelf: { xs: 'flex-start', sm: 'center' } }}
                disabled={restore.isPending}
                onClick={() => restore.mutate({ lineId: l.id, action: 'restore' })}
                aria-label={`Restore line ${l.id}`}
              >
                Restore
              </Button>
            ) : null}
          </Stack>
        ))}
      </Stack>
    </Panel>
  );
}

export function VoidLineDialog({
  caseId,
  line,
  onClose,
  onVoided,
}: {
  caseId: number;
  line: CporCaseLine | null;
  onClose: () => void;
  onVoided: () => void;
}) {
  const [reason, setReason] = useState('');
  const done = (then: () => void) => {
    setReason('');
    write.reset();
    then();
  };
  const write = useLineWrite(caseId, () => done(onVoided));
  return (
    <Dialog open={line != null} onClose={() => !write.isPending && done(onClose)} maxWidth="sm" fullWidth aria-labelledby="void-line-title">
      <DialogTitle id="void-line-title">Void this line?</DialogTitle>
      <DialogContent>
        <Typography variant="body2" sx={{ mb: 1.5 }}>
          {line?.product_name ?? line?.product_sku}: {fmtInt(line?.estimate_qty ?? 0)} planned units. The line no longer counts
          in any total. It stays on the case with your name and reason, and can be restored.
        </Typography>
        {write.isError ? <Alert severity="error" sx={{ mb: 1.5 }}>{userFacingError(write.error)}</Alert> : null}
        <TextField
          label="Reason"
          value={reason}
          onChange={(e) => setReason(e.target.value)}
          fullWidth
          multiline
          minRows={2}
          required
          inputProps={{ 'data-testid': 'void-line-reason', maxLength: 500 }}
        />
      </DialogContent>
      <DialogActions>
        <Button onClick={() => done(onClose)} disabled={write.isPending}>
          Cancel
        </Button>
        <Button
          variant="contained"
          color="error"
          disabled={write.isPending || !reason.trim()}
          onClick={() => line && write.mutate({ lineId: line.id, action: 'void', reason: reason.trim() })}
          data-testid="void-line-confirm"
        >
          Void line
        </Button>
      </DialogActions>
    </Dialog>
  );
}
