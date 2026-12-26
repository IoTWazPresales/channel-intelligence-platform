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
  TextField,
  Typography,
} from '@mui/material';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';

import {
  coverEvidence,
  MAX_MARGIN_PLUS_REBATE,
  rateEvidence,
  rateText,
  TERM_PROPOSALS_KEY,
  TERM_PROPOSALS_URL,
  typedNumber,
  typedRate,
  weeksText,
  type TermProposal,
  type TermProposals,
} from '@/features/commercial-planner/commercialTerms';
import { apiGet, apiPatch, apiPost } from '@/lib/api';

/** Proposals are worked out from the tenant's own cases and line-ups; reading them saves nothing. */
export function useTermProposals() {
  return useQuery({
    queryKey: TERM_PROPOSALS_KEY,
    queryFn: ({ signal }) => apiGet<TermProposals>(TERM_PROPOSALS_URL, { signal }),
    staleTime: 60_000,
  });
}

function useAfterTermsSaved(onClose: () => void) {
  const qc = useQueryClient();
  return async () => {
    onClose();
    await qc.invalidateQueries({ queryKey: ['commercial-planner'] });
    await qc.invalidateQueries({ queryKey: ['lineup', 'budget-position'] });
  };
}

/** One term: an empty or saved value, its evidence, and a button that copies the proposal into the field. */
function TermField({
  id,
  label,
  value,
  onChange,
  invalid,
  proposal,
  loading,
  failed,
  evidence,
  show,
}: {
  id: string;
  label: string;
  value: string;
  onChange: (next: string) => void;
  invalid: boolean;
  proposal: TermProposal | undefined;
  loading: boolean;
  failed: boolean;
  evidence: (p: TermProposal | undefined) => string;
  show: (value: number) => string;
}) {
  const typed = typedNumber(value);
  const proposed = proposal?.value ?? null;
  return (
    <Box data-testid={`term-field-${id}`}>
      <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1} alignItems={{ sm: 'flex-start' }}>
        <TextField
          label={label}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          size="small"
          fullWidth
          placeholder="Unknown"
          InputLabelProps={{ shrink: true }}
          error={invalid}
          helperText={typed == null ? 'Empty means unknown.' : show(typed)}
          inputProps={{ inputMode: 'decimal', 'data-testid': `term-input-${id}` }}
        />
        {proposed != null ? (
          <Button
            size="small"
            variant="outlined"
            onClick={() => onChange(String(proposed))}
            disabled={typed === proposed}
            sx={{ flexShrink: 0, mt: { sm: 0.5 } }}
            data-testid={`term-use-${id}`}
          >
            Use {show(proposed)}
          </Button>
        ) : null}
      </Stack>
      <Typography variant="caption" color="text.secondary" data-testid={`term-evidence-${id}`} sx={{ display: 'block', px: 1.75, mt: 0.5 }}>
        {loading ? 'Looking for evidence…' : failed ? 'The evidence could not be loaded. You can still type a value.' : evidence(proposal)}
      </Typography>
    </Box>
  );
}

function start(value: number | null | undefined): string {
  return value == null ? '' : String(value);
}

export type CustomerTermsTarget = {
  customerId: number;
  customerName: string;
  termId: number | null;
  margin?: number | null;
  rebate?: number | null;
  coverWeeks?: number | null;
};

/** Mount it only while open: the fields start from the saved values, or empty. */
export function CustomerTermsDialog({ target, onClose }: { target: CustomerTermsTarget; onClose: () => void }) {
  const proposals = useTermProposals();
  const found = proposals.data?.customers?.find((row) => row.customer_id === target.customerId);
  const [margin, setMargin] = useState(start(target.margin));
  const [rebate, setRebate] = useState(start(target.rebate));
  const [cover, setCover] = useState(start(target.coverWeeks));
  const m = typedRate(margin);
  const r = typedRate(rebate);
  const weeks = typedNumber(cover);
  const coverInvalid = cover.trim() !== '' && (weeks == null || weeks <= 0 || weeks > 52);
  const tooHigh = m != null && r != null && m + r >= MAX_MARGIN_PLUS_REBATE;
  const missing = [m == null ? 'margin' : null, r == null ? 'rebate' : null].filter(Boolean).join(' and ');
  const afterSaved = useAfterTermsSaved(onClose);
  const save = useMutation({
    mutationFn: () => {
      const body: Record<string, number | null> = { customer_margin_pct: m as number, customer_rebate_pct: r as number };
      if (weeks !== (target.coverWeeks ?? null)) body.target_cover_weeks = weeks;
      return target.termId != null
        ? apiPatch(`/api/v1/commercial-planner/customer-terms/${target.termId}`, body)
        : apiPost('/api/v1/commercial-planner/customer-terms', { customer_id: target.customerId, ...body });
    },
    onSuccess: afterSaved,
  });
  const shared = { loading: proposals.isLoading, failed: proposals.isError };
  return (
    <Dialog open onClose={() => !save.isPending && onClose()} fullWidth maxWidth="sm">
      <DialogTitle>{target.termId != null ? 'Edit commercial terms' : 'Create commercial terms'}</DialogTitle>
      <DialogContent>
        <Stack spacing={2} sx={{ pt: 1 }}>
          <Typography variant="body2">{target.customerName}</Typography>
          <TermField
            {...shared}
            id="margin"
            label="Customer margin (0.12 is 12%)"
            value={margin}
            onChange={setMargin}
            invalid={margin.trim() !== '' && m == null}
            proposal={found?.proposed.customer_margin_pct}
            evidence={rateEvidence}
            show={rateText}
          />
          <TermField
            {...shared}
            id="rebate"
            label="Rebate or support (0.03 is 3%)"
            value={rebate}
            onChange={setRebate}
            invalid={rebate.trim() !== '' && r == null}
            proposal={found?.proposed.customer_rebate_pct}
            evidence={rateEvidence}
            show={rateText}
          />
          <TermField
            {...shared}
            id="cover"
            label="Target cover (weeks)"
            value={cover}
            onChange={setCover}
            invalid={coverInvalid}
            proposal={found?.proposed.target_cover_weeks}
            evidence={coverEvidence}
            show={weeksText}
          />
          {missing ? (
            <Alert severity="info" data-testid="terms-both-needed">
              Margin and rebate are saved together, so both must be known. Still unknown: {missing}. Until then this
              customer has no terms and is left out of the reservation. Type 0 only if the rate really is 0.
            </Alert>
          ) : null}
          {tooHigh ? <Alert severity="warning">Margin and rebate together must stay below 92%.</Alert> : null}
          {save.isError ? (
            <Alert severity="error">{(save.error as Error)?.message || 'The terms could not be saved.'}</Alert>
          ) : null}
        </Stack>
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose} disabled={save.isPending}>
          Cancel
        </Button>
        <Button
          variant="contained"
          disabled={save.isPending || m == null || r == null || tooHigh || coverInvalid}
          onClick={() => save.mutate()}
          data-testid="customer-terms-save"
        >
          {save.isPending ? 'Saving…' : 'Save'}
        </Button>
      </DialogActions>
    </Dialog>
  );
}

export type DistributorTermsTarget = {
  distributorId: number;
  distributorName: string;
  termId: number | null;
  margin?: number | null;
};

export function DistributorTermsDialog({ target, onClose }: { target: DistributorTermsTarget; onClose: () => void }) {
  const proposals = useTermProposals();
  const found = proposals.data?.distributors?.find((row) => row.distributor_id === target.distributorId);
  const [margin, setMargin] = useState(start(target.margin));
  const m = typedRate(margin);
  const afterSaved = useAfterTermsSaved(onClose);
  const save = useMutation({
    mutationFn: () =>
      target.termId != null
        ? apiPatch(`/api/v1/commercial-planner/distributor-terms/${target.termId}`, { distributor_margin_pct: m })
        : apiPost('/api/v1/commercial-planner/distributor-terms', {
            distributor_id: target.distributorId,
            distributor_margin_pct: m,
          }),
    onSuccess: afterSaved,
  });
  return (
    <Dialog open onClose={() => !save.isPending && onClose()} fullWidth maxWidth="sm">
      <DialogTitle>{target.termId != null ? 'Edit commercial terms' : 'Create commercial terms'}</DialogTitle>
      <DialogContent>
        <Stack spacing={2} sx={{ pt: 1 }}>
          <Typography variant="body2">{target.distributorName}</Typography>
          <TermField
            loading={proposals.isLoading}
            failed={proposals.isError}
            id="distributor-margin"
            label="Distributor margin (0.08 is 8%)"
            value={margin}
            onChange={setMargin}
            invalid={margin.trim() !== '' && m == null}
            proposal={found?.proposed.distributor_margin_pct}
            evidence={rateEvidence}
            show={rateText}
          />
          {save.isError ? (
            <Alert severity="error">{(save.error as Error)?.message || 'The terms could not be saved.'}</Alert>
          ) : null}
        </Stack>
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose} disabled={save.isPending}>
          Cancel
        </Button>
        <Button
          variant="contained"
          disabled={save.isPending || m == null}
          onClick={() => save.mutate()}
          data-testid="distributor-terms-save"
        >
          {save.isPending ? 'Saving…' : 'Save'}
        </Button>
      </DialogActions>
    </Dialog>
  );
}
