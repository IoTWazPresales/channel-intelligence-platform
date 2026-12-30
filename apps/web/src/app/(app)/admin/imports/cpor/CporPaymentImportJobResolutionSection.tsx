'use client';

/**
 * Matching of a CPOR payment file: customers, distributors and cases. The screen, its bulk actions and
 * its drawer are the ones of the CPOR cases; the importer context makes them work on payments.
 */

import { Alert, Box, Typography } from '@mui/material';
import { useQuery } from '@tanstack/react-query';

import { fmtCompact } from '@/features/promotions-funding/format';

import { formatCporNumber } from './CporBulkActions';
import { CporMatchingWorkspace } from './CporHistoricalImportJobResolutionSection';
import type { CporHistoricalSummary } from './cporHistoricalSteward.config';
import { CPOR_PAYMENTS_IMPORTER, CporImporterProvider } from './cporImporter';
import { CporPaymentAccount } from './CporPaymentAccount';
import { CporPaymentChecks } from './CporPaymentChecks';
import { asPaymentSummary, cporPaymentQueryKeys, fetchCporPaymentFocus } from './cporPaymentImportApi';

function About({ summary }: { summary: CporHistoricalSummary }) {
  const { file_account: account, ignored } = asPaymentSummary(summary);
  return (
    <Alert severity="info" data-testid="cpor-payment-summary">
      <CporPaymentAccount account={account} />
      <Typography variant="caption" component="div">
        A case takes a payment on the same case code, or on an exact part of a combined code. A payment never changes the
        status of a case.
        {ignored?.names.length ? ` ${formatCporNumber(ignored.names.length)} name(s) or code(s) are ignored.` : ''}
      </Typography>
    </Alert>
  );
}

/** What CIP already has for the case ID a person came with (`?code=`). */
function CodeFocus({ code }: { code: string }) {
  const focus = useQuery({
    queryKey: cporPaymentQueryKeys.focus(code),
    queryFn: ({ signal }) => fetchCporPaymentFocus(code, signal),
  });
  const rows = focus.data?.focus_rows ?? [];
  const found = rows.map((r) =>
    `${r.payment_status ?? 'no status'} ${fmtCompact(r.amount, r.currency_code ?? undefined)}${r.case_id == null ? ' (without a case)' : ''}`);
  return (
    <Alert severity="info" data-testid="cpor-payment-code-focus">
      Case ID <strong>{code}</strong>:{' '}
      {focus.isLoading
        ? 'reading its payments in CIP…'
        : focus.isError
          ? 'its payments in CIP could not be read.'
          : rows.length
            ? `${rows.length} payment(s) in CIP: ${found.join(', ')}.`
            : 'CIP has no payment with this case ID yet.'}{' '}
      The Cases tab below is filtered to it.
    </Alert>
  );
}

export function CporPaymentImportJobResolutionSection({
  importJobId,
  focusCode,
  pipelineRunning,
  onAsyncPipelineStarted,
}: {
  importJobId: number;
  /** Case ID carried from a Promotions & Funding link (`?code=`). */
  focusCode?: string | null;
  pipelineRunning?: boolean;
  onAsyncPipelineStarted?: (args: { importJobId: number; taskId?: string | null }) => void;
}) {
  return (
    <CporImporterProvider value={CPOR_PAYMENTS_IMPORTER}>
      {focusCode ? <Box sx={{ mb: 2 }}><CodeFocus code={focusCode} /></Box> : null}
      <CporMatchingWorkspace
        key={importJobId}
        importJobId={importJobId}
        pipelineRunning={pipelineRunning}
        onAsyncPipelineStarted={onAsyncPipelineStarted}
        focusCode={focusCode}
        about={(summary) => (
          <>
            <CporPaymentChecks
              importJobId={importJobId}
              checks={asPaymentSummary(summary).payment_checks ?? []}
              revision={summary.revision}
              busy={pipelineRunning}
            />
            <About summary={summary} />
          </>
        )}
      />
    </CporImporterProvider>
  );
}
