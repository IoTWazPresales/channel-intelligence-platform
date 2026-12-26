'use client';

import { Alert, Box, Button, Skeleton, Stack, Typography } from '@mui/material';
import { useState } from 'react';

import {
  CustomerTermsDialog,
  DistributorTermsDialog,
  useTermProposals,
  type CustomerTermsTarget,
  type DistributorTermsTarget,
} from '@/features/commercial-planner/CommercialTermsDialogs';
import { rateText, weeksText, type TermProposal } from '@/features/commercial-planner/commercialTerms';
import { Panel } from '@/features/workbench-ui/Panel';
import { StatusChip } from '@/features/workbench-ui/controls';

function Figure({
  label,
  saved,
  proposal,
  show,
}: {
  label: string;
  saved: number | null;
  proposal: TermProposal;
  show: (value: number) => string;
}) {
  const note = proposal.note === 'varies_by_deal' ? ', varies' : proposal.note === 'few_deals' ? ', few deals' : '';
  return (
    <Box sx={{ minWidth: 0 }}>
      <Typography variant="caption" color="text.secondary" sx={{ display: 'block' }}>
        {label}
      </Typography>
      <Typography variant="body2" sx={{ fontWeight: saved == null ? 400 : 600 }}>
        {saved == null ? 'Not set' : show(saved)}
      </Typography>
      <Typography variant="caption" color="text.secondary" sx={{ display: 'block' }}>
        {proposal.value == null ? 'No evidence' : `Proposed ${show(proposal.value)}${note}`}
      </Typography>
    </Box>
  );
}

function Row({
  testId,
  name,
  confirmed,
  onReview,
  children,
}: {
  testId: string;
  name: string;
  confirmed: boolean;
  onReview: () => void;
  children: React.ReactNode;
}) {
  return (
    <Box
      data-testid={testId}
      sx={{
        display: 'grid',
        gap: 1.5,
        alignItems: 'center',
        gridTemplateColumns: { xs: 'repeat(3, minmax(0, 1fr))', md: 'minmax(0, 2fr) repeat(3, minmax(0, 1fr)) auto' },
        px: 2,
        py: 1.25,
        borderTop: 1,
        borderColor: 'divider',
      }}
    >
      <Stack direction="row" spacing={1} alignItems="center" sx={{ minWidth: 0, gridColumn: { xs: '1 / -1', md: 'auto' } }}>
        <Typography variant="body2" sx={{ fontWeight: 600, overflowWrap: 'anywhere' }}>
          {name}
        </Typography>
        <StatusChip label={confirmed ? 'Saved' : 'To confirm'} tone={confirmed ? 'success' : 'warning'} />
      </Stack>
      {children}
      <Button
        size="small"
        variant="outlined"
        onClick={onReview}
        aria-label={`Review terms for ${name}`}
        sx={{ gridColumn: { xs: '1 / -1', md: '-2 / -1' }, justifySelf: { xs: 'start', md: 'end' } }}
      >
        Review
      </Button>
    </Box>
  );
}

/** Every reporting customer and every distributor with evidence, to confirm one at a time. */
export function TermProposalsPanel() {
  const { data, isLoading, isError, refetch } = useTermProposals();
  const [customer, setCustomer] = useState<CustomerTermsTarget | null>(null);
  const [distributor, setDistributor] = useState<DistributorTermsTarget | null>(null);
  if (isError) {
    return (
      <Alert
        severity="error"
        data-testid="term-proposals-error"
        action={<Button size="small" onClick={() => void refetch()}>Retry</Button>}
      >
        The proposed terms could not be loaded. You can still add terms by hand.
      </Alert>
    );
  }
  if (isLoading || !data) return <Skeleton variant="rounded" height={160} data-testid="term-proposals-loading" />;
  const customers = data.customers ?? [];
  const distributors = data.distributors ?? [];
  return (
    <Stack spacing={2} data-testid="term-proposals">
      <Panel
        title="Customers"
        subtitle="Proposed from your own cases and line-ups. Nothing is saved until you review a customer and press Save. Margin and rebate must both be known to save."
        flush
      >
        {customers.length === 0 ? (
          <Typography variant="body2" color="text.secondary" sx={{ px: 2, pb: 2 }}>
            No reporting customers yet.
          </Typography>
        ) : null}
        {customers.map((row) => (
          <Row
            key={row.customer_id}
            testId={`term-proposal-customer-${row.customer_id}`}
            name={row.customer_name}
            confirmed={row.term_id != null}
            onReview={() =>
              setCustomer({
                customerId: row.customer_id,
                customerName: row.customer_name,
                termId: row.term_id,
                margin: row.saved.customer_margin_pct,
                rebate: row.saved.customer_rebate_pct,
                coverWeeks: row.saved.target_cover_weeks,
              })
            }
          >
            <Figure label="Margin" saved={row.saved.customer_margin_pct} proposal={row.proposed.customer_margin_pct} show={rateText} />
            <Figure label="Rebate" saved={row.saved.customer_rebate_pct} proposal={row.proposed.customer_rebate_pct} show={rateText} />
            <Figure label="Target cover" saved={row.saved.target_cover_weeks} proposal={row.proposed.target_cover_weeks} show={weeksText} />
          </Row>
        ))}
      </Panel>
      <Panel title="Distributors" subtitle="Distributor margin, proposed the same way." flush>
        {distributors.length === 0 ? (
          <Typography variant="body2" color="text.secondary" sx={{ px: 2, pb: 2 }}>
            No distributor margin is on file in your cases or line-ups.
          </Typography>
        ) : null}
        {distributors.map((row) => (
          <Row
            key={row.distributor_id}
            testId={`term-proposal-distributor-${row.distributor_id}`}
            name={row.distributor_name}
            confirmed={row.term_id != null}
            onReview={() =>
              setDistributor({
                distributorId: row.distributor_id,
                distributorName: row.distributor_name,
                termId: row.term_id,
                margin: row.saved.distributor_margin_pct,
              })
            }
          >
            <Figure label="Margin" saved={row.saved.distributor_margin_pct} proposal={row.proposed.distributor_margin_pct} show={rateText} />
          </Row>
        ))}
      </Panel>
      {customer ? <CustomerTermsDialog key={customer.customerId} target={customer} onClose={() => setCustomer(null)} /> : null}
      {distributor ? (
        <DistributorTermsDialog key={distributor.distributorId} target={distributor} onClose={() => setDistributor(null)} />
      ) : null}
    </Stack>
  );
}
