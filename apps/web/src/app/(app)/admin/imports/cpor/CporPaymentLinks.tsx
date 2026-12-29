'use client';

import {
  Alert,
  Box,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  MenuItem,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableRow,
  TextField,
  Typography,
} from '@mui/material';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';

import { StewardPendingButton } from '@/features/import-steward/StewardPendingButton';
import { invalidateAfterCaseWrite } from '@/features/promotions-funding/calendarClashKeys';
import { canRunImportTemplate, useStewardWriteAccess } from '@/features/shell/stewardAccess';
import { safeDisplayError } from '@/lib/api';

import { formatCporAmounts, formatCporNumber } from './CporBulkActions';
import {
  cporPaymentQueryKeys,
  fetchCporPaymentLinks,
  linkCporPayments,
  type CporLinkRule,
  type CporLinksPreview,
  type CporLinkSum,
} from './cporPaymentImportApi';

const RULES: Record<CporLinkRule, string> = {
  exact: 'The same case code',
  part: 'One of the codes of a combined case code',
  move: 'Moved from a case that was made for payments',
};

const fits = (preview: CporLinksPreview) => preview.groups.total.payments + preview.groups.several.payments;

/**
 * Payments that are in CIP without a case, and the cases that fit them now. Nothing links by itself:
 * a person sees the counts and the amounts first, then links with one button.
 */
export function CporPaymentLinks({
  /** Leave out the note that no case fits, where it would only be in the way. */
  onlyWhenFound = false,
}: {
  onlyWhenFound?: boolean;
}) {
  const qc = useQueryClient();
  const access = useStewardWriteAccess();
  const mayLink = canRunImportTemplate(access, 'cpor_payment_evidence');
  const [asking, setAsking] = useState<CporLinksPreview | null>(null);
  const [choices, setChoices] = useState<Record<string, number>>({});
  const query = useQuery({
    queryKey: cporPaymentQueryKeys.links,
    queryFn: ({ signal }) => fetchCporPaymentLinks(signal),
    refetchOnWindowFocus: false,
  });
  const link = useMutation({
    mutationFn: (preview: CporLinksPreview) => linkCporPayments(preview.token, choices),
    onSuccess: () => {
      setAsking(null);
      setChoices({});
      void invalidateAfterCaseWrite(qc);
      // The overlay and the payments of an open case.
      void qc.invalidateQueries({ queryKey: ['cpor'] });
    },
    onError: () => {
      // Refused because the list is old: show it as it is now.
      setAsking(null);
      void qc.invalidateQueries({ queryKey: cporPaymentQueryKeys.links });
    },
  });
  const now = query.data;
  const { total, several, none } = now?.groups ?? {};
  const chosen = (asking?.several ?? []).filter((s) => choices[s.code]);
  const going = (asking?.groups.total.payments ?? 0) + chosen.reduce((n, s) => n + s.payments, 0);

  if (!now || !total || !several || !none) {
    if (!query.isError || onlyWhenFound) return null;
    return <Alert severity="error">Payments without a case could not be read: {safeDisplayError(query.error)}</Alert>;
  }
  const done = link.data && !link.isPending ? (
    <Alert severity="success" onClose={() => link.reset()} data-testid="cpor-links-done">
      {formatCporNumber(link.data.payments)} payment(s) are linked to {formatCporNumber(link.data.cases)} case(s). No case
      status was changed.
    </Alert>
  ) : null;
  const failed = link.isError ? (
    <Alert severity="error" onClose={() => link.reset()} data-testid="cpor-links-error">{safeDisplayError(link.error)}</Alert>
  ) : null;
  if (!fits(now)) {
    return (
      <>
        {done}
        {failed}
        {onlyWhenFound || !none.payments ? null : (
          <Alert severity="info" data-testid="cpor-links-none">
            {formatCporNumber(none.payments)} payment(s) in CIP have no case ({formatCporAmounts(none.amounts)}). No case fits
            their {formatCporNumber(none.codes)} case code(s) yet.
          </Alert>
        )}
      </>
    );
  }
  return (
    <>
      {done}
      {failed}
      <Alert
        severity="warning"
        data-testid="cpor-links-found"
        action={(
          <Button color="inherit" variant="outlined" size="small" onClick={() => setAsking(now)} data-testid="cpor-links-open">
            {mayLink ? 'Review and link…' : 'Show…'}
          </Button>
        )}
      >
        <strong>There are payments in CIP to link.</strong>{' '}
        {total.payments
          ? `${formatCporNumber(total.payments)} payment(s) fit ${formatCporNumber(total.cases)} case(s): ${formatCporAmounts(total.amounts)}. `
          : ''}
        {several.payments
          ? `${formatCporNumber(several.payments)} payment(s) fit more than one case, so you choose. `
          : ''}
        Nothing is linked until you confirm.
      </Alert>
      {asking ? (
        <Dialog open onClose={() => !link.isPending && setAsking(null)} maxWidth="lg" fullWidth data-testid="cpor-links-dialog">
          <DialogTitle>Link payments to their cases</DialogTitle>
          <DialogContent dividers>
            <LinkGroups preview={asking} />
            <Typography variant="body2" sx={{ my: 1 }}>
              Each payment keeps its own customer and amount. No case status changes.
              {asking.customer_not_on_case
                ? ` ${formatCporNumber(asking.customer_not_on_case)} payment(s) have a customer that is not on the case. They are linked and shown there as such.`
                : ''}
            </Typography>
            {asking.several.length ? (
              <Box sx={{ my: 2 }} data-testid="cpor-links-several">
                <Typography variant="subtitle2">More than one case fits ({asking.several.length})</Typography>
                <Typography variant="caption" color="text.secondary">
                  Choose the case, or leave it open. An open one is not linked.
                </Typography>
                {asking.several.map((s) => (
                  <Box key={s.code} sx={{ borderTop: 1, borderColor: 'divider', py: 1 }}>
                    <Typography variant="body2" sx={{ overflowWrap: 'anywhere' }}>
                      <strong>{s.code}</strong> · {formatCporNumber(s.payments)} payment(s) · {formatCporAmounts(s.amounts)}
                    </Typography>
                    <TextField
                      select size="small" fullWidth sx={{ mt: 1 }}
                      label={`Case for ${s.code}`}
                      value={choices[s.code] ?? ''}
                      onChange={(e) => setChoices((prev) => {
                        const next = { ...prev };
                        if (e.target.value) next[s.code] = Number(e.target.value);
                        else delete next[s.code];
                        return next;
                      })}
                    >
                      <MenuItem value="">Leave open</MenuItem>
                      {s.fits.map((f) => (
                        <MenuItem key={f.case_id} value={f.case_id} sx={{ whiteSpace: 'normal' }}>
                          {[f.case_code, f.case_name === f.case_code ? null : f.case_name, f.customers.join(', '), f.status]
                            .filter(Boolean).join(' · ')}
                        </MenuItem>
                      ))}
                    </TextField>
                  </Box>
                ))}
              </Box>
            ) : null}
            <LinkCases preview={asking} />
          </DialogContent>
          <DialogActions>
            <Button onClick={() => setAsking(null)} disabled={link.isPending}>Cancel</Button>
            <StewardPendingButton
              variant="contained"
              pending={link.isPending}
              pendingLabel="Linking…"
              disabled={!mayLink || !going}
              onClick={() => link.mutate(asking)}
              data-testid="cpor-links-confirm"
            >
              Link {formatCporNumber(going)} payment(s)
            </StewardPendingButton>
          </DialogActions>
        </Dialog>
      ) : null}
    </>
  );
}

function LinkGroups({ preview }: { preview: CporLinksPreview }) {
  const line = (label: string, s: CporLinkSum, bold = false) => (
    <TableRow key={label} sx={bold ? { '& td, & th': { fontWeight: 700 } } : undefined}>
      <TableCell component="th" scope="row" sx={{ minWidth: 150 }}>{label}</TableCell>
      <TableCell align="right">{formatCporNumber(s.payments)}</TableCell>
      <TableCell align="right">{formatCporNumber(s.cases)}</TableCell>
      <TableCell align="right">{formatCporAmounts(s.amounts)}</TableCell>
      <TableCell align="right">{formatCporAmounts(s.paid_amounts)}</TableCell>
    </TableRow>
  );
  return (
    <Box sx={{ overflowX: 'auto' }}>
      <Table size="small" data-testid="cpor-links-groups">
        <TableHead>
          <TableRow>
            <TableCell>How it fits</TableCell>
            {['Payments', 'Cases', 'Amount', 'Of this, paid'].map((h) => <TableCell key={h} align="right">{h}</TableCell>)}
          </TableRow>
        </TableHead>
        <TableBody>
          {(Object.keys(RULES) as CporLinkRule[])
            .filter((rule) => preview.groups[rule].payments)
            .map((rule) => line(RULES[rule], preview.groups[rule]))}
          {line('Will be linked', preview.groups.total, true)}
          {preview.groups.none.payments ? line('No case fits: stays as it is', preview.groups.none) : null}
        </TableBody>
      </Table>
    </Box>
  );
}

function LinkCases({ preview }: { preview: CporLinksPreview }) {
  if (!preview.cases.length) return null;
  return (
    <details data-testid="cpor-links-cases" open={preview.cases.length <= 20}>
      <summary>The cases ({formatCporNumber(preview.cases_total)})</summary>
      <Box sx={{ overflow: 'auto', maxHeight: 360 }}>
        <Table size="small" stickyHeader>
          <TableHead>
            <TableRow>
              {['Case', 'Customer', 'Status', 'How it fits'].map((h) => <TableCell key={h}>{h}</TableCell>)}
              {['Payments', 'Amount'].map((h) => <TableCell key={h} align="right">{h}</TableCell>)}
            </TableRow>
          </TableHead>
          <TableBody>
            {preview.cases.map((c) => (
              <TableRow key={`${c.case_id}-${c.rule}`}>
                <TableCell sx={{ overflowWrap: 'anywhere' }}>{c.case_code}</TableCell>
                <TableCell>{c.customers.join(', ') || '—'}</TableCell>
                <TableCell>{c.status}</TableCell>
                <TableCell>{RULES[c.rule]}</TableCell>
                <TableCell align="right">{formatCporNumber(c.payments)}</TableCell>
                <TableCell align="right">{formatCporAmounts(c.amounts)}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </Box>
      {preview.cases_total > preview.cases.length ? (
        <Typography variant="caption" color="text.secondary">
          {preview.cases.length} of {formatCporNumber(preview.cases_total)} are shown. All of them are linked.
        </Typography>
      ) : null}
    </details>
  );
}
