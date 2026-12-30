'use client';

import { Alert, Box, Chip, Stack, Table, TableBody, TableCell, TableHead, TableRow, Typography } from '@mui/material';
import type { ColDef } from 'ag-grid-community';
import { useQuery } from '@tanstack/react-query';
import { useMemo } from 'react';

import { EnterpriseDataGrid } from '@/components/EnterpriseDataGrid';
import { ModuleDataSection } from '@/components/ModuleDataSection';
import { apiGet } from '@/lib/api';
import { NO_SUPPORT_DUE } from '@/features/promotions-funding/noSupportDue';

type PayRow = {
  id: number;
  credit_note_id: string | null;
  case_status_raw: string | null;
  payment_status: string | null;
  payment_date: string | null;
  amount: number | null;
  currency_code: string;
  customer_token: string | null;
  customer_name: string | null;
  /** False: the case has no line of this customer. The payment still counts here. */
  customer_on_case: boolean;
  distributor_token: string | null;
  description: string | null;
};

/** What one customer of the case is owed and was paid. The rows add up to the case. */
type CustomerRecon = {
  customer_id: number | null;
  customer_name: string | null;
  owed_amount: number | null;
  paid_amount: number | null;
  outstanding_amount: number | null;
  paid_other_currency: Record<string, number>;
  payment_count: number;
  on_case: boolean;
};

type ReconExplanation = { field: string; source: string; rule: string };

type PaymentRecon = {
  case_id: number;
  case_code: string | null;
  currency_code: string;
  owed_amount: number | null;
  paid_amount: number | null;
  outstanding_amount: number | null;
  owed_amount_file: number | null;
  no_support_due_lines?: number;
  no_support_due_calculated?: number | null;
  paid_other_currency_amount: number | null;
  paid_other_currencies: string[];
  last_payment_date: string | null;
  credit_note_ids: string[];
  recon_status: string;
  flags: string[];
  explanations: ReconExplanation[];
  paid_row_count: number;
  pending_row_count: number;
  payment_evidence_count: number;
  customers?: CustomerRecon[];
  /** To know, not to act on: a payment never changes the status of a case. */
  information?: Array<{ code: string; message: string }>;
};

function money(v: number | null | undefined): string {
  if (v == null) return '—';
  return Number(v).toFixed(2);
}

const NOT_ON_CASE = 'Customer not on this case';

function CustomersTable({ recon }: { recon: PaymentRecon }) {
  const rows = recon.customers ?? [];
  if (rows.length < 2 && rows.every((r) => r.on_case)) return null;
  return (
    <Box sx={{ overflowX: 'auto' }}>
      <Table size="small" data-testid="cpor-recon-customers">
        <TableHead>
          <TableRow>
            <TableCell>Customer</TableCell>
            {['Owed', 'Paid', 'Outstanding'].map((h) => (
              <TableCell key={h} align="right">{h} {recon.currency_code}</TableCell>
            ))}
            <TableCell align="right">Paid in another currency</TableCell>
            <TableCell align="right">Payments</TableCell>
          </TableRow>
        </TableHead>
        <TableBody>
          {rows.map((r) => (
            <TableRow key={r.customer_id ?? 'none'}>
              <TableCell sx={{ minWidth: 140 }}>
                {r.customer_name ?? 'Customer not matched'}
                {r.on_case || r.customer_id == null ? null : (
                  <Chip size="small" color="warning" variant="outlined" label={NOT_ON_CASE} sx={{ ml: 1 }} />
                )}
              </TableCell>
              <TableCell align="right">{money(r.owed_amount)}</TableCell>
              <TableCell align="right">{money(r.paid_amount)}</TableCell>
              <TableCell align="right">{money(r.outstanding_amount)}</TableCell>
              <TableCell align="right">
                {Object.entries(r.paid_other_currency).map(([ccy, n]) => `${ccy} ${money(n)}`).join(' and ') || '—'}
              </TableCell>
              <TableCell align="right">{r.payment_count}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </Box>
  );
}

export function CporPaymentEvidencePanel({ caseId }: { caseId: number }) {
  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: ['cpor', 'case', caseId, 'payment-evidence'],
    queryFn: ({ signal }) =>
      apiGet<{ items: PayRow[]; total: number }>(
        `/api/v1/cpor/cases/${caseId}/payment-evidence`,
        { signal },
      ),
  });

  const reconQ = useQuery({
    queryKey: ['cpor', 'case', caseId, 'payment-recon'],
    queryFn: ({ signal }) =>
      apiGet<PaymentRecon>(`/api/v1/cpor/cases/${caseId}/payment-recon`, { signal }),
    enabled: caseId > 0,
  });

  const columnDefs = useMemo<ColDef<PayRow>[]>(
    () => [
      { field: 'credit_note_id', headerName: 'CN / deduction', width: 130 },
      {
        field: 'payment_status',
        headerName: 'Payment',
        width: 120,
        cellRenderer: (p: { value?: string }) =>
          p.value ? <Chip size="small" label={p.value} /> : null,
      },
      { field: 'payment_date', headerName: 'Date', width: 110 },
      {
        field: 'amount',
        headerName: 'Amount',
        width: 110,
        valueFormatter: (p) => (p.value == null ? '' : Number(p.value).toFixed(2)),
      },
      { field: 'currency_code', headerName: 'CCY', width: 70 },
      { field: 'case_status_raw', headerName: 'File case status', width: 130 },
      {
        field: 'customer_name',
        headerName: 'Customer',
        flex: 1,
        minWidth: 160,
        valueGetter: (p) => p.data?.customer_name ?? p.data?.customer_token ?? '',
        cellRenderer: (p: { value?: string; data?: PayRow }) => (
          <>
            {p.value}
            {p.data?.customer_on_case === false ? (
              <Chip size="small" color="warning" variant="outlined" label={NOT_ON_CASE} sx={{ ml: 1 }} />
            ) : null}
          </>
        ),
      },
      { field: 'distributor_token', headerName: 'Distributor token', width: 140 },
      { field: 'description', headerName: 'Description', flex: 1, minWidth: 160 },
    ],
    [],
  );

  const recon = reconQ.data;

  return (
    <Stack spacing={1} data-testid="cpor-payment-evidence-panel">
      <Typography variant="h6">Payments / recon</Typography>
      <Typography variant="body2" color="text.secondary">
        Owed is approved case support (line ttl_support). Paid is mapped payment/CN evidence
        with status paid, processed, or closed. File case status does not overwrite CIP workflow.
      </Typography>
      {reconQ.isError ? (
        <Alert severity="error" data-testid="cpor-payment-recon-error">
          {String((reconQ.error as Error).message)}
        </Alert>
      ) : null}
      {recon ? (
        <Stack spacing={1} data-testid="cpor-payment-recon">
          <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap>
            <Chip
              size="small"
              label={`Owed ${money(recon.owed_amount)} ${recon.currency_code}`}
              data-testid="cpor-recon-owed"
            />
            {recon.no_support_due_lines ? (
              <Chip
                size="small"
                variant="outlined"
                label={`${NO_SUPPORT_DUE} on ${recon.no_support_due_lines} ${recon.no_support_due_lines === 1 ? 'line' : 'lines'} (calculated ${money(recon.no_support_due_calculated)})`}
                data-testid="cpor-recon-no-support-due"
              />
            ) : null}
            <Chip
              size="small"
              color="info"
              label={`Paid ${money(recon.paid_amount)} ${recon.currency_code}`}
              data-testid="cpor-recon-paid"
            />
            <Chip
              size="small"
              color={
                recon.recon_status === 'cleared'
                  ? 'success'
                  : recon.recon_status === 'overpaid' || recon.recon_status === 'fx_undeclared'
                    ? 'warning'
                    : 'default'
              }
              label={`Outstanding ${money(recon.outstanding_amount)} ${recon.currency_code}`}
              data-testid="cpor-recon-outstanding"
            />
            <Chip size="small" variant="outlined" label={recon.recon_status} data-testid="cpor-recon-status" />
            {recon.owed_amount_file != null ? (
              <Chip
                size="small"
                variant="outlined"
                label={`File owed ${money(recon.owed_amount_file)}`}
                data-testid="cpor-recon-owed-file"
              />
            ) : null}
            {recon.paid_other_currency_amount != null ? (
              <Chip
                size="small"
                color="warning"
                label={`Other CCY paid ${money(recon.paid_other_currency_amount)} (${recon.paid_other_currencies.join(', ')}) — not converted`}
                data-testid="cpor-recon-fx"
              />
            ) : null}
            {recon.flags.map((f) => (
              <Chip key={f} size="small" color="warning" variant="outlined" label={f} />
            ))}
          </Stack>
          {(recon.information ?? []).map((i) => (
            <Alert key={i.code} severity="info" data-testid={`cpor-recon-info-${i.code}`}>{i.message}</Alert>
          ))}
          <CustomersTable recon={recon} />
          <Typography variant="caption" color="text.secondary" data-testid="cpor-recon-explain">
            {(recon.explanations || []).map((e) => `${e.field}: ${e.rule}`).join(' · ')}
          </Typography>
          {recon.credit_note_ids.length ? (
            <Typography variant="caption" color="text.secondary">
              CN ids: {recon.credit_note_ids.join(', ')}
              {recon.last_payment_date ? ` · last paid ${recon.last_payment_date}` : ''}
            </Typography>
          ) : null}
        </Stack>
      ) : null}
      <ModuleDataSection
        isLoading={isLoading}
        isError={isError}
        error={isError ? new Error(String((error as Error)?.message ?? 'Failed to load payment evidence')) : null}
        onRetry={() => void refetch()}
        isEmpty={(data?.total ?? 0) === 0}
        empty={{
          title: 'No payment / CN evidence for this case',
          description:
            'Paid is mapped payment and credit-note evidence. Upload the payment evidence file in the Import Centre.',
          primary: { label: 'Upload payment evidence', href: '/admin/imports?template=cpor_payment_evidence' },
        }}
        loadingLabel="Loading payment evidence…"
      >
        <EnterpriseDataGrid
          rowData={data?.items ?? []}
          columnDefs={columnDefs}
          height={280}
          gridOptions={{ getRowId: (p) => String(p.data.id) }}
        />
      </ModuleDataSection>
    </Stack>
  );
}
