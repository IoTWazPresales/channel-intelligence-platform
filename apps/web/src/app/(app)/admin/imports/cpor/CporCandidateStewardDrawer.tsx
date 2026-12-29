'use client';

import { Alert, Box, Button, Checkbox, Chip, FormControlLabel, Stack, Typography } from '@mui/material';
import { useCallback, useMemo, useState, type ReactNode } from 'react';

import { EntitySearchAutocomplete } from '@/features/commercial-planner/EntitySearchAutocomplete';
import {
  confidenceBand,
  confidenceBandColor,
  confidenceBandLabel,
} from '@/features/import-steward/confidenceBand';
import { StewardDrawerChrome } from '@/features/import-steward/StewardDrawerChrome';
import { StewardEvidenceSummary } from '@/features/import-steward/StewardEvidenceSummary';
import { StewardSuggestionCards } from '@/features/import-steward/StewardSuggestionCards';
import type { ImportStewardCandidateRowBase } from '@/features/import-steward/importStewardCandidateWorkspace.types';
import { useStewardWriteAccess } from '@/features/shell/stewardAccess';
import { safeDisplayError } from '@/lib/api';

import { formatCporAmounts } from './CporBulkActions';
import type {
  CporAmounts,
  CporCandidateSuggestion,
  CporEntityTabId,
  CporHistoricalCandidate,
  CporVersionGroupBrief,
  PreviousProduct,
  CporPlanClass,
} from './cporHistoricalSteward.config';
import {
  cporDimLabel,
  fetchCporDimOptions,
  type CporDimPick,
} from './cporHistoricalImportApi';

export function cporMatchReason(reason: string): string {
  if (reason.startsWith('exact_key_collision')) return 'Several master records match this identifier';
  if (reason === 'prefix_match') return 'Shared prefix only';
  if (reason.startsWith('fuzzy_')) return 'Similar spelling only';
  return reason.replace(/_/g, ' ').replace(/:/g, ' · ');
}

export function cporSuggestionReason(s: CporCandidateSuggestion): string {
  if (s.reason.startsWith('fuzzy_')) return `${Math.round(s.score * 100)}% text similarity`;
  return cporMatchReason(s.reason);
}

export type CporStewardRow = ImportStewardCandidateRowBase & {
  confidence_band?: CporHistoricalCandidate['confidence_band'];
  previous?: PreviousProduct;
  token: string;
  plan_class?: CporPlanClass | string | null;
  suggestions?: CporCandidateSuggestion[];
  version_groups?: CporVersionGroupBrief[];
  /** Affected case codes from staging enrichment (Unit C S6 payload). */
  case_codes?: string[];
  /** Of payments. */
  amounts?: CporAmounts;
  /** Of a case code: what the payments say about it. */
  payment_customers?: string[];
  window?: string | null;
  promotion_type_raw?: string | null;
};

export function CporCandidateStewardDrawer({
  candidate,
  entity,
  busy,
  onClose,
  onMap,
  otherActions,
  sharedName,
  onMapShared,
  planTarget,
}: {
  /** Create and ignore: the same actions as for the ticked names of the list. */
  otherActions?: ReactNode;
  /** For a name several products share: the products, and the choice per customer and period. */
  sharedName?: ReactNode;
  /** For a shared name: one product for all its rows, which is checked before it is saved. */
  onMapShared?: (dimId: number) => void;
  planTarget?: string;
  candidate: CporStewardRow;
  entity: CporEntityTabId;
  busy?: boolean;
  onClose: () => void;
  onMap: (args: { token: string; dimId: number; rememberName?: boolean }) => Promise<void>;
}) {
  const access = useStewardWriteAccess();
  const [remember, setRemember] = useState(false);
  const allowAlias = entity !== 'product' && entity !== 'case' && access.known && access.allowed;
  const [target, setTarget] = useState<CporDimPick | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const [mappingDimId, setMappingDimId] = useState<number | null>(null);

  const fetchOptions = useCallback(
    (q: string, signal: AbortSignal) => fetchCporDimOptions(entity, q, signal),
    [entity]
  );

  const runMap = async (dimId: number) => {
    setError(null);
    setPending(true);
    setMappingDimId(dimId);
    try {
      await onMap({ token: candidate.token, dimId, rememberName: allowAlias && remember });
      setTarget(null);
      onClose();
    } catch (e) {
      setError(safeDisplayError(e));
    } finally {
      setPending(false);
      setMappingDimId(null);
    }
  };

  const suggestions = candidate.suggestions ?? [];
  const uniqueReady = candidate.plan_class === 'ready_to_map' && suggestions.length === 1;
  const band = candidate.confidence_band ?? (uniqueReady ? confidenceBand(candidate.confidence_score) : null);

  const suggestionItems = useMemo(
    () =>
      suggestions.map((s) => ({
        targetId: s.dim_id,
        label: s.label,
        score: uniqueReady ? s.score : null,
        reason: cporSuggestionReason(s),
        detail: s.support,
        onMap: (dimId: number) => {
          void runMap(dimId);
        },
        mapPending: pending && mappingDimId === s.dim_id,
        mapDisabled: Boolean(busy || pending),
      })),
    // runMap closes over latest candidate/busy — recreate when those change
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [suggestions, uniqueReady, pending, mappingDimId, busy, candidate.token, entity, allowAlias, remember]
  );

  // A case code is its own code, so there the payments say more.
  const caseCodes = entity === 'case' ? [] : (candidate.case_codes ?? []).filter(Boolean);
  const aboutCase = entity === 'case'
    ? [candidate.payment_customers?.join(', '), candidate.window, candidate.promotion_type_raw].filter(Boolean).join(' · ')
    : '';

  const override = (
    <Stack spacing={1} data-testid="cpor-historical-drawer-override-search">
      <Typography variant="subtitle2">None of these — search…</Typography>
      <EntitySearchAutocomplete<CporDimPick>
        label={`Map ${entity} to…`}
        value={target}
        onChange={setTarget}
        fetchOptions={fetchOptions}
        getOptionLabel={cporDimLabel}
        disabled={busy || pending}
      />
      <Button
        variant="outlined"
        disabled={!target || busy || pending}
        onClick={() => {
          if (!target) return;
          if (onMapShared) onMapShared(target.id);
          else void runMap(target.id);
        }}
        data-testid="cpor-historical-drawer-map"
      >
        {pending && mappingDimId === target?.id ? 'Mapping…' : onMapShared ? 'Use this product for all open rows…' : 'Map token (override)'}
      </Button>
    </Stack>
  );

  return (
    <StewardDrawerChrome
      title={`Map ${entity}`}
      onClose={onClose}
      rootTestId="cpor-historical-candidate-steward-drawer"
      closeTestId="cpor-historical-steward-drawer-close"
      ariaLabel="CPOR historical candidate steward"
    >
      <Stack spacing={2} data-testid="cpor-historical-drawer-intelligence">
        <Box>
          <Typography variant="caption" color="text.secondary">
            Token
          </Typography>
          <Typography variant="body1" sx={{ fontWeight: 600, wordBreak: 'break-word' }}>
            {candidate.token}
          </Typography>
        </Box>
        {planTarget ? (
          <Typography variant="body2" color="success.main" sx={{ overflowWrap: 'anywhere' }}>
            → {planTarget}
          </Typography>
        ) : null}
        <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap alignItems="center">
          {candidate.plan_class ? (
            <Chip
              size="small"
              label={String(candidate.plan_class).replace(/_/g, ' ')}
              data-testid="cpor-historical-drawer-plan-class"
            />
          ) : null}
          {band ? (
            <Chip
              size="small"
              variant="outlined"
              color={confidenceBandColor(band)}
              label={confidenceBandLabel(band)}
              data-testid="cpor-historical-drawer-confidence-band"
            />
          ) : null}
        </Stack>
        {candidate.match_reason ? (
          <Typography variant="caption" color="text.secondary" data-testid="cpor-historical-drawer-match-reason">
            {cporMatchReason(candidate.match_reason)}
          </Typography>
        ) : null}

        {allowAlias && (
          <FormControlLabel
            control={<Checkbox checked={remember} disabled={busy || pending}
              onChange={(_, checked) => setRemember(checked)} />}
            label="When I map this name, remember it for future imports from this source"
          />
        )}
        {sharedName}
        {!sharedName && entity === 'product' && suggestions.some((s) => s.support) ? (
          <Typography variant="caption" color="text.secondary">
            A scope is one distributor, customer and promotion. History runs up to the end of the promotion. Stock may
            have sold since.
          </Typography>
        ) : null}
        {sharedName ? override : (
          <StewardSuggestionCards
            suggestions={suggestionItems}
            testId="cpor-historical-suggestion"
            overrideSlot={override}
          />
        )}

        {otherActions}

        <StewardEvidenceSummary
          sampleRawValues={candidate.sample_raw_values}
          affectedRowCount={candidate.row_count}
          totalUnits={candidate.total_units}
          totalReportedValue={candidate.total_reported_value}
          amount={candidate.amounts ? formatCporAmounts(candidate.amounts) : undefined}
          testId="cpor-historical-drawer-evidence"
          extras={
            aboutCase ? (
              <Typography variant="body2" data-testid="cpor-payment-drawer-about-case">{aboutCase}</Typography>
            ) : caseCodes.length > 0 ? (
              <Stack spacing={0.5}>
                <Typography variant="caption" color="text.secondary">
                  Affected cases
                </Typography>
                <Stack direction="row" spacing={0.5} flexWrap="wrap" useFlexGap>
                  {caseCodes.map((c) => (
                    <Chip key={c} size="small" label={c} data-testid={`cpor-historical-drawer-case-${c}`} />
                  ))}
                </Stack>
              </Stack>
            ) : null
          }
        />

        {error ? <Alert severity="error">{error}</Alert> : null}
      </Stack>
    </StewardDrawerChrome>
  );
}
