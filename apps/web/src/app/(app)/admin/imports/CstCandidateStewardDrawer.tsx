'use client';

import { Alert, Box, Button, Chip, Stack, Typography } from '@mui/material';
import { useCallback, useEffect, useMemo, useState } from 'react';

import { EntitySearchAutocomplete } from '@/features/commercial-planner/EntitySearchAutocomplete';
import {
  confidenceBand,
  confidenceBandColor,
  confidenceBandLabel,
} from '@/features/import-steward/confidenceBand';
import { StewardDrawerChrome } from '@/features/import-steward/StewardDrawerChrome';
import { StewardEvidenceSummary } from '@/features/import-steward/StewardEvidenceSummary';
import { StewardSuggestionCards } from '@/features/import-steward/StewardSuggestionCards';
import { apiGet, safeDisplayError } from '@/lib/api';

import { CstCandidateEvidenceCard, CstCandidateMatchSummary, matchReasonLabel } from './CstCandidateEvidenceCard';
import type {
  CstCandidateEvidence,
  CstCandidateSuggestion,
  CstEntityTabId,
  CstMappingCandidate,
} from './cstImportSteward.config';
import { DsiEligibleProductPicker } from './dsi/DsiEligibleProductPicker';

type DimPick = { id: number; label: string };

const IDENTIFIER_LABELS: Record<string, string> = {
  part_number: 'Part number',
  barcode: 'Barcode',
  sales_model: 'Sales model',
  any_identifier: 'Product code (older layout)',
  customer_code: 'Customer product code',
};

type IdentifierMatch = { slot?: string; token?: string; status?: string; tier?: string | null; product_ids?: number[] };
type IdentifierRow = { identifiers?: Record<string, string>; tier?: string | null; matched?: IdentifierMatch[] };

function matchText(m: IdentifierMatch | undefined): string {
  if (!m) return '';
  if (m.status === 'unique') return `matches product ${m.product_ids?.[0] ?? ''} (${m.tier ?? ''})`;
  if (m.status === 'ambiguous') return `matches ${m.product_ids?.length ?? 'several'} products`;
  return 'no match';
}

/** Every identifier the candidate's rows carried, with what each matched (N-0111). */
function CandidateIdentifiers({ context }: { context: Record<string, unknown> | null | undefined }) {
  const rows = (context?.identifier_rows as IdentifierRow[] | undefined) ?? [];
  const conflicts = Number(context?.identifier_conflict_rows ?? 0);
  if (!rows.length && !conflicts) return null;
  return (
    <Stack spacing={1} data-testid="cst-import-identifiers">
      {conflicts > 0 ? (
        <Alert severity="warning" data-testid="cst-import-identifier-conflict">
          {conflicts} {conflicts === 1 ? 'row carries' : 'rows carry'} identifiers that point at different products.{' '}
          {conflicts === 1 ? 'It is' : 'They are'} not loaded until you choose the product.
        </Alert>
      ) : null}
      <Typography variant="subtitle2">Identifiers on these rows</Typography>
      {rows.map((r, i) => (
        <Box key={i} sx={{ border: 1, borderColor: 'divider', borderRadius: 1, p: 1 }}>
          {Object.entries(r.identifiers ?? {}).map(([slot, token]) => (
            <Typography key={slot} variant="body2">
              {IDENTIFIER_LABELS[slot] ?? slot}: <strong>{token}</strong>
              {r.matched ? (
                <Typography component="span" variant="caption" color="text.secondary">
                  {' '}
                  · {matchText(r.matched.find((m) => m.slot === slot))}
                </Typography>
              ) : null}
            </Typography>
          ))}
        </Box>
      ))}
    </Stack>
  );
}

async function fetchProductOptions(q: string, signal: AbortSignal): Promise<DimPick[]> {
  const res = await apiGet<{ items: { id: number; sku?: string | null; sales_model_name?: string | null; marketing_name?: string | null }[] }>(
    `/api/v1/products?page=1&page_size=25&q=${encodeURIComponent(q)}`,
    { signal }
  );
  return (res.items ?? []).map((p) => ({
    id: p.id,
    label: (p.sales_model_name || p.marketing_name || p.sku || String(p.id)).trim(),
  }));
}

async function fetchLocationOptions(
  customerId: number,
  q: string,
  signal: AbortSignal
): Promise<DimPick[]> {
  const rows = await apiGet<
    { id: number; location_code?: string | null; location_name?: string | null }[]
  >(`/api/v1/customers/${customerId}/locations`, { signal });
  const needle = q.trim().toLowerCase();
  return (rows ?? [])
    .filter((loc) => {
      if (!needle) return true;
      const code = (loc.location_code || '').toLowerCase();
      const name = (loc.location_name || '').toLowerCase();
      return code.includes(needle) || name.includes(needle);
    })
    .slice(0, 25)
    .map((loc) => ({
      id: loc.id,
      label: (loc.location_name || loc.location_code || String(loc.id)).trim(),
    }));
}

/** The drawer's evidence (read only): the match, candidate products and this customer's shipments. */
function useCandidateEvidence(candidate: CstMappingCandidate, enabled: boolean) {
  const [evidence, setEvidence] = useState<CstCandidateEvidence | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!enabled) return;
    const ctrl = new AbortController();
    setEvidence(null);
    setError(null);
    apiGet<CstCandidateEvidence>(
      `/api/v1/imports/jobs/${candidate.import_job_id}/cst-candidates/${candidate.id}/evidence`,
      { signal: ctrl.signal }
    )
      .then((ev) => setEvidence(ev && Array.isArray(ev.products) ? ev : null))
      .catch((e) => {
        if (!ctrl.signal.aborted) setError(safeDisplayError(e));
      });
    return () => ctrl.abort();
  }, [candidate.import_job_id, candidate.id, enabled]);
  return { evidence, error };
}

export function CstCandidateStewardDrawer({
  candidate,
  entity,
  customerId,
  busy,
  onClose,
  onResolve,
  onIgnore,
  onRestore,
}: {
  candidate: CstMappingCandidate;
  entity: CstEntityTabId;
  customerId: number | null;
  busy?: boolean;
  onClose: () => void;
  onResolve: (entityId: number) => Promise<void>;
  onIgnore: () => Promise<void>;
  /** Bring an ignored code back: it needs a match again. */
  onRestore?: () => Promise<void>;
}) {
  const [target, setTarget] = useState<DimPick | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const [mappingDimId, setMappingDimId] = useState<number | null>(null);
  const [pickedProductId, setPickedProductId] = useState<number | ''>('');
  const { evidence, error: evidenceError } = useCandidateEvidence(candidate, entity === 'product');

  const fetchOptions = useCallback(
    async (q: string, signal: AbortSignal) => {
      if (entity === 'product') return fetchProductOptions(q, signal);
      if (entity === 'customer') {
        const rows = await apiGet<{ id: number; name: string; code: string }[]>(
          `/api/v1/imports/cst/upload-customers?q=${encodeURIComponent(q)}`, { signal }
        );
        return rows.map((row) => ({ id: row.id, label: `${row.name} (${row.code})` }));
      }
      if (customerId == null) return Promise.resolve([]);
      return fetchLocationOptions(customerId, q, signal);
    },
    [entity, customerId]
  );

  const runResolve = async (entityId: number) => {
    setError(null);
    setPending(true);
    setMappingDimId(entityId);
    try {
      await onResolve(entityId);
      setTarget(null);
      onClose();
    } catch (e) {
      setError(safeDisplayError(e));
    } finally {
      setPending(false);
      setMappingDimId(null);
    }
  };

  const runRestore = async () => {
    setPending(true);
    setError(null);
    try {
      await onRestore?.();
    } catch (e) {
      setError(safeDisplayError(e));
    } finally {
      setPending(false);
    }
  };

  const runIgnore = async () => {
    setError(null);
    setPending(true);
    try {
      await onIgnore();
      onClose();
    } catch (e) {
      setError(safeDisplayError(e));
    } finally {
      setPending(false);
    }
  };

  const suggestions: CstCandidateSuggestion[] = candidate.suggestions ?? [];
  const band = confidenceBand(candidate.confidence_score);

  const suggestionItems = useMemo(
    () =>
      suggestions.map((s) => ({
        targetId: s.dim_id,
        label: s.label,
        score: s.score,
        reason: [
          matchReasonLabel(s.reason) || s.reason,
          s.leftover ? `left over ${s.leftover}` : '',
          s.file_barcodes?.length ? `file barcode ${s.file_barcodes.join(', ')}` : '',
          s.file_barcodes?.length ? `catalogue barcode ${s.catalogue_barcodes?.join(', ') || 'none'}` : '',
        ]
          .filter(Boolean)
          .join(' · '),
        onMap: (dimId: number) => {
          void runResolve(dimId);
        },
        mapPending: pending && mappingDimId === s.dim_id,
        mapDisabled: Boolean(busy || pending),
      })),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [suggestions, pending, mappingDimId, busy, candidate.id, entity]
  );

  return (
    <StewardDrawerChrome
      title={`Map ${entity}`}
      onClose={onClose}
      rootTestId="cst-import-candidate-steward-drawer"
      closeTestId="cst-import-steward-drawer-close"
      ariaLabel="Sell-through import candidate steward"
    >
      <Stack spacing={2} data-testid="cst-import-drawer-body">
        <Box>
          <Typography variant="caption" color="text.secondary">
            Token
          </Typography>
          <Typography variant="body1" sx={{ fontWeight: 600, wordBreak: 'break-word' }}>
            {candidate.normalized_key}
          </Typography>
        </Box>
        <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap alignItems="center">
          <Chip size="small" label={candidate.status} data-testid="cst-import-drawer-status" />
          {band ? (
            <Chip
              size="small"
              variant="outlined"
              color={confidenceBandColor(band)}
              label={confidenceBandLabel(band)}
              data-testid="cst-import-drawer-confidence"
            />
          ) : null}
          {candidate.match_reason ? (
            <Typography variant="caption" color="text.secondary" title={candidate.match_reason}>
              {matchReasonLabel(candidate.match_reason)}
            </Typography>
          ) : null}
        </Stack>

        <StewardEvidenceSummary
          sampleRawValues={candidate.sample_raw_values}
          affectedRowCount={candidate.row_count}
          totalUnits={candidate.total_units}
          totalReportedValue={candidate.total_reported_value}
          testId="cst-import-evidence-summary"
        />

        {entity === 'product' ? <CandidateIdentifiers context={candidate.context} /> : null}

        {entity === 'product' && evidence ? <CstCandidateMatchSummary evidence={evidence} /> : null}

        {entity === 'product' && evidence && evidence.products.length > 0 ? (
          <Stack spacing={1.5} data-testid="cst-import-candidate-products">
            <CstCandidateEvidenceCard evidence={evidence} />
            {/* The picker's table is wider than a phone: it scrolls sideways here, leaving DSI's view as it is. */}
            <Box sx={{ overflowX: 'auto' }} data-testid="cst-import-candidate-picker-scroll">
              <DsiEligibleProductPicker
                caption="Candidate products — choose one to map"
                products={evidence.products}
                selectedProductId={pickedProductId}
                onSelectProductId={setPickedProductId}
                disabled={Boolean(busy || pending)}
              />
            </Box>
            <Box>
              <Button
                size="small"
                variant="contained"
                disabled={pickedProductId === '' || busy || pending}
                onClick={() => pickedProductId !== '' && void runResolve(pickedProductId)}
                data-testid="cst-import-map-picked"
              >
                Map to selected product
              </Button>
            </Box>
          </Stack>
        ) : null}

        {entity === 'product' && evidenceError ? (
          <Alert severity="warning" data-testid="cst-import-evidence-error">
            Evidence could not be loaded: {evidenceError}
          </Alert>
        ) : null}

        <StewardSuggestionCards
          suggestions={suggestionItems}
          testId="cst-import-suggestion-cards"
          overrideSlot={
            <Stack spacing={1} data-testid="cst-import-override-search">
              <Typography variant="subtitle2">Override search</Typography>
              {entity === 'location' && customerId == null ? (
                <Alert severity="warning">
                  Customer context missing for this job — location override search is unavailable.
                </Alert>
              ) : (
                <EntitySearchAutocomplete<DimPick>
                  value={target}
                  onChange={setTarget}
                  fetchOptions={fetchOptions}
                  getOptionLabel={(o) => o.label}
                  label={entity === 'product' ? 'Search product master' : entity === 'customer' ? 'Search Customer Master' : 'Search locations'}
                  disabled={Boolean(busy || pending)}
                />
              )}
              <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap>
                <Button
                  size="small"
                  variant="contained"
                  disabled={!target || busy || pending}
                  onClick={() => target && void runResolve(target.id)}
                  data-testid="cst-import-override-map"
                >
                  Map to selected
                </Button>
                {candidate.status === 'ignored' && onRestore ? (
                  <Button
                    size="small"
                    variant="outlined"
                    disabled={busy || pending}
                    onClick={() => void runRestore()}
                    data-testid="cst-import-restore"
                  >
                    Bring back
                  </Button>
                ) : (
                  <Button
                    size="small"
                    variant="outlined"
                    color="inherit"
                    disabled={busy || pending || candidate.status === 'ignored'}
                    onClick={() => void runIgnore()}
                    data-testid="cst-import-ignore"
                  >
                    Ignore token
                  </Button>
                )}
              </Stack>
            </Stack>
          }
        />

        {error ? (
          <Alert severity="error" onClose={() => setError(null)} data-testid="cst-import-drawer-error">
            {error}
          </Alert>
        ) : null}
      </Stack>
    </StewardDrawerChrome>
  );
}
