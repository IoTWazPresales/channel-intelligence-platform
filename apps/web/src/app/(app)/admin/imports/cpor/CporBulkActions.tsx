'use client';

import { Alert, Box, Checkbox, FormControlLabel, Stack, TextField, Typography } from '@mui/material';
import { useQuery } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import { EntitySearchAutocomplete } from '@/features/commercial-planner/EntitySearchAutocomplete';
import { StewardBulkActionInlineForm } from '@/features/import-steward/StewardBulkActionInlineForm';
import type { StewardBulkResultRow } from '@/features/import-steward/StewardBulkResultPanel';
import { StewardBulkSection } from '@/features/import-steward/StewardBulkSection';
import type {
  StewardBulkApplyResponse,
  StewardBulkPlanSlice,
  StewardBulkPreviewResponse,
  StewardBulkRun,
  StewardCatalogOpt,
} from '@/features/import-steward/stewardEngine.types';
import { useStewardBulkSteward } from '@/features/import-steward/useStewardBulkSteward';
import { apiGet } from '@/lib/api';

import { cporDimLabel, fetchCporDimOptions, type CporDimPick } from './cporHistoricalImportApi';
import type { CporEntityTabId } from './cporHistoricalSteward.config';
import { CPOR_BULK_CONFIG } from './cporHistoricalSteward.engineConfig';

export type CporBulkRow = { id: number; token: string; row_count: number };

export type CporBulkAction =
  | 'map_customer'
  | 'map_distributor'
  | 'resolve_product'
  | 'create_provisional_customer'
  | 'create_provisional_distributor'
  | 'ignore'
  | 'restore';

export const CPOR_MAP_ACTION = {
  product: 'resolve_product',
  customer: 'map_customer',
  distributor: 'map_distributor',
} as const satisfies Record<CporEntityTabId, CporBulkAction>;

export const CPOR_CREATE_ACTION = {
  product: null,
  customer: 'create_provisional_customer',
  distributor: 'create_provisional_distributor',
} as const satisfies Record<CporEntityTabId, CporBulkAction | null>;

/** Everything a person can do with open names of one kind. A planner makes no new records. */
export function cporActionsFor(entity: CporEntityTabId, mayCreate: boolean): CporBulkAction[] {
  const create = CPOR_CREATE_ACTION[entity];
  return [CPOR_MAP_ACTION[entity], ...(create && mayCreate ? [create] : []), 'ignore'];
}

export type CporBulkResult = {
  candidate_id: number;
  entity_type: CporEntityTabId;
  token: string;
  ok: boolean;
  row_count: number;
  outcome?: 'mapped' | 'created' | 'ignored' | 'restored';
  detail?: string | null;
  skip_reason?: string | null;
  target_label?: string | null;
  proposed_display_name?: string | null;
  existing?: { id: number; name: string; code: string | null } | null;
  /** In a product preview, for a name several products share. */
  shared_name?: { products: number; rows: number; other_rows: number; of_this_name: boolean } | null;
};

/** One confirmed action. The screen runs it, so the names lock and the list stays usable. */
export type CporBulkRun = {
  action: CporBulkAction;
  rows: CporBulkRow[];
  send: () => Promise<StewardBulkApplyResponse>;
};

type Effect = {
  rows: number;
  rows_stay_out?: number;
  cases: number;
  planned_units: number;
  sold_units: number;
  support: number;
  support_usd: number;
  currency_code: string | null;
  cases_whole: string[];
  cases_partly: string[];
  cases_in_cip: string[];
};

const NO_PLAN: StewardBulkPlanSlice = {
  applyAllConfirmOpen: false,
  setApplyAllConfirmOpen: () => {},
  applyResolutionPlan: { isPending: false, mutateAsync: async () => undefined },
  readyPlanCandidateIds: [],
};

export const formatCporNumber = (n: number) => n.toLocaleString('en-US', { maximumFractionDigits: 2 });

function CaseList({ title, codes }: { title: string; codes: string[] }) {
  if (!codes.length) return null;
  return (
    <details open={codes.length <= 10}>
      <summary>{title} ({codes.length})</summary>
      <Typography variant="body2" sx={{ overflowWrap: 'anywhere', maxHeight: 160, overflowY: 'auto' }}>
        {codes.join(', ')}
      </Typography>
    </details>
  );
}

function EffectNote({ effect, bringBack }: { effect: Effect; bringBack: boolean }) {
  return (
    <Alert severity={bringBack ? 'info' : 'warning'} data-testid="cpor-bulk-effect">
      <Typography variant="body2">
        <strong>{formatCporNumber(effect.rows)} row(s) in {formatCporNumber(effect.cases)} case(s)</strong>{' '}
        {bringBack ? 'come back into the import' : 'are left out of the import'}:{' '}
        {formatCporNumber(effect.planned_units)} planned units, {formatCporNumber(effect.sold_units)} sold units,{' '}
        {formatCporNumber(effect.support)} {effect.currency_code ?? ''} support ({formatCporNumber(effect.support_usd)} USD).
      </Typography>
      <CaseList
        title={bringBack ? 'Cases that load again' : 'Cases that do not load at all'}
        codes={effect.cases_whole}
      />
      <CaseList
        title={bringBack ? 'Cases that get these rows back' : 'Cases that load without these rows'}
        codes={effect.cases_partly}
      />
      {effect.rows_stay_out ? (
        <Typography variant="body2">
          {formatCporNumber(effect.rows_stay_out)} row(s) stay out, because another name on them is ignored too.
        </Typography>
      ) : null}
      {!bringBack && effect.cases_in_cip.length ? (
        <Typography variant="body2">
          {effect.cases_in_cip.length} of these cases are already in CIP. Ignoring removes nothing that was loaded
          before.
        </Typography>
      ) : null}
    </Alert>
  );
}

/** What one product for the whole of a shared name means. */
function SharedNote({ shared }: { shared: NonNullable<CporBulkResult['shared_name']> }) {
  return (
    <Typography variant="body2" color="warning.main" data-testid="cpor-bulk-shared">
      {shared.of_this_name
        ? `${shared.products} products share this name.`
        : `${shared.products} ${shared.products === 1 ? 'product has' : 'products share'} this name, and this is not one of them.`}{' '}
      {formatCporNumber(shared.rows)} row(s) get this version.{' '}
      {shared.other_rows
        ? `${formatCporNumber(shared.other_rows)} of them ${shared.other_rows === 1 ? 'has' : 'have'} a suggestion for another one.`
        : 'None of them has a suggestion for another one.'}
    </Typography>
  );
}

function PreviewList({
  preview,
  mapExisting,
  onMapExisting,
}: {
  preview: StewardBulkPreviewResponse;
  mapExisting: ReadonlySet<number>;
  onMapExisting: (ids: number[], on: boolean) => void;
}) {
  const results = preview.results as unknown as CporBulkResult[];
  const effect = preview.totals?.effect as Effect | undefined;
  const skipped = results.filter((r) => !r.ok);
  const existing = skipped.filter((r) => r.existing).map((r) => r.candidate_id);
  const shared = results.filter((r) => r.ok && r.shared_name);
  const others = shared.reduce((n, r) => n + r.shared_name!.other_rows, 0);
  const line = (r: CporBulkResult) => (
    <Box key={r.candidate_id} sx={{ borderTop: 1, borderColor: 'divider', py: 0.75, overflowWrap: 'anywhere' }}>
      <Typography variant="body2">
        {r.token}
        {r.ok && r.proposed_display_name && r.proposed_display_name !== r.token ? (
          <> → <strong>{r.proposed_display_name}</strong></>
        ) : null}
      </Typography>
      <Typography variant="caption" color={r.ok ? 'text.secondary' : 'warning.main'} component="div">
        {r.row_count} row(s){r.detail ? ` · ${r.detail}` : ''}
      </Typography>
      {r.ok && r.shared_name ? <SharedNote shared={r.shared_name} /> : null}
      {!r.ok && r.existing ? (
        <FormControlLabel
          control={(
            <Checkbox
              size="small"
              checked={mapExisting.has(r.candidate_id)}
              onChange={(_, on) => onMapExisting([r.candidate_id], on)}
            />
          )}
          label={`Map ${r.token} to the existing ${r.existing.name}`}
        />
      ) : null}
    </Box>
  );
  return (
    <Stack spacing={1.5} data-testid={CPOR_BULK_CONFIG.bulkTestIds.previewTable}>
      {effect ? <EffectNote effect={effect} bringBack={preview.action === 'restore'} /> : null}
      {shared.length ? (
        <Alert severity="warning" data-testid="cpor-bulk-shared-warning">
          {shared.length === 1 ? 'Several products share this name.' : `Several products share ${shared.length} of these names.`}{' '}
          Every open row gets the same version here, whatever its customer or dates.{' '}
          {others ? `${formatCporNumber(others)} row(s) have a suggestion for another version.` : ''}
        </Alert>
      ) : null}
      {skipped.length ? (
        <Box data-testid="cpor-bulk-preview-skipped">
          <Typography variant="subtitle2">Skipped ({skipped.length}). The others still go through.</Typography>
          {existing.length > 1 ? (
            <FormControlLabel
              control={(
                <Checkbox
                  size="small"
                  checked={existing.every((id) => mapExisting.has(id))}
                  onChange={(_, on) => onMapExisting(existing, on)}
                />
              )}
              label={`Map all ${existing.length} names that already exist to the existing record`}
            />
          ) : null}
          {skipped.map(line)}
        </Box>
      ) : null}
      <Box>
        <Typography variant="subtitle2">Goes through ({results.length - skipped.length})</Typography>
        {results.filter((r) => r.ok).map(line)}
      </Box>
    </Stack>
  );
}

/** A product choice makes no alias here: which version a name means depends on the period. */
const ACTION_LABELS = { resolve_product: 'Map to existing product', ignore: 'Ignore' };

const DIALOG: Record<CporBulkAction, { title: string; verb: string }> = {
  map_customer: { title: 'Map to an existing customer', verb: 'Map' },
  map_distributor: { title: 'Map to an existing distributor', verb: 'Map' },
  resolve_product: { title: 'Map to an existing product', verb: 'Map' },
  create_provisional_customer: { title: 'Create provisional customers', verb: 'Create' },
  create_provisional_distributor: { title: 'Create provisional distributors', verb: 'Create' },
  ignore: { title: 'Ignore names', verb: 'Ignore' },
  restore: { title: 'Bring back ignored names', verb: 'Bring back' },
};

/**
 * The matching actions of a historical CPOR job, for one name (drawer) or for the ticked ones (list).
 * Built on the shared bulk steps: choose, preview, confirm, result per name.
 */
export function CporBulkActions({
  importJobId,
  entity,
  rows,
  actions,
  initialAction,
  mayCreate,
  onRun,
  onClose,
  previewAtOnce = false,
  productId,
}: {
  importJobId: number;
  entity: CporEntityTabId | null;
  rows: CporBulkRow[];
  actions: CporBulkAction[];
  initialAction: CporBulkAction;
  mayCreate: boolean;
  onRun: (run: CporBulkRun) => void;
  onClose: () => void;
  /** Nothing to fill in: go straight to the preview. */
  previewAtOnce?: boolean;
  /** The product that was already picked elsewhere. */
  productId?: number;
}) {
  const [target, setTarget] = useState<CporDimPick | null>(null);
  const [preferred, setPreferred] = useState<CporDimPick | null>(null);
  const [remember, setRemember] = useState(false);
  const [names, setNames] = useState<Record<number, string>>({});
  const [mapExisting, setMapExisting] = useState<ReadonlySet<number>>(() => new Set());
  const ids = useMemo(() => rows.map((r) => r.id), [rows]);

  const bulk = useStewardBulkSteward({
    importJobId,
    selectedIds: ids,
    setSelectedIds: () => {},
    setBulkMode: () => {},
    onInvalidate: () => {},
    onBulkClosed: onClose,
    initialAction,
    getBulkBodyExtras: (action) => {
      if (action === 'map_customer' || action === 'map_distributor') return { raw_token: undefined, remember_name: remember };
      if (action === 'resolve_product') {
        return {
          raw_token: undefined, confirm_ineligible_product: undefined, audit_note: undefined,
          ...(productId ? { product_id: productId } : {}),
        };
      }
      if (action.startsWith('create_')) {
        return {
          display_names: Object.fromEntries(ids.filter((id) => names[id]?.trim()).map((id) => [id, names[id]!.trim()])),
        };
      }
      return {};
    },
    applyInBackground: (run: StewardBulkRun) => {
      const seen = run.preview.results as unknown as CporBulkResult[];
      const map = Object.fromEntries(
        seen.filter((r) => r.existing && mapExisting.has(r.candidate_id)).map((r) => [r.candidate_id, r.existing!.id])
      );
      const others = Object.fromEntries(
        seen.filter((r) => r.ok && r.shared_name).map((r) => [r.candidate_id, r.shared_name!.other_rows])
      );
      onRun({
        action: run.action as CporBulkAction,
        rows,
        send: () => run.send({
          expected_rows: Object.fromEntries(seen.map((r) => [r.candidate_id, r.row_count])),
          ...(Object.keys(map).length ? { map_existing: map } : {}),
          ...(Object.keys(others).length ? { expected_other_rows: others } : {}),
        }),
      });
    },
    config: CPOR_BULK_CONFIG,
  });
  const action = bulk.bulkAction as CporBulkAction;
  const creatingCustomer = action === 'create_provisional_customer';

  // The button that opened this names the action, also when the form is already open.
  const { setBulkAction, setBulkProductId, bulkPreview } = bulk;
  useEffect(() => setBulkAction(initialAction), [initialAction, setBulkAction]);
  useEffect(() => { if (productId) setBulkProductId(String(productId)); }, [productId, setBulkProductId]);

  // Ticks belong to the preview they were made in.
  useEffect(() => setMapExisting(new Set()), [bulk.previewData]);

  const started = useRef(false);
  useEffect(() => {
    if (!previewAtOnce || started.current) return;
    started.current = true;
    void bulkPreview.mutateAsync().catch(() => {});
  }, [previewAtOnce, bulkPreview]);

  const regions = useQuery({
    queryKey: ['catalog-regions'],
    enabled: creatingCustomer,
    queryFn: ({ signal }) => apiGet<StewardCatalogOpt[]>('/api/v1/catalog/regions', { signal }),
  });
  const channels = useQuery({
    queryKey: ['catalog-channels'],
    enabled: creatingCustomer,
    queryFn: ({ signal }) => apiGet<StewardCatalogOpt[]>('/api/v1/catalog/channels', { signal }),
  });

  const fetchTargets = useCallback(
    (q: string, signal: AbortSignal) => fetchCporDimOptions(entity ?? 'product', q, signal),
    [entity]
  );
  const fetchDistributors = useCallback(
    (q: string, signal: AbortSignal) => fetchCporDimOptions('distributor', q, signal),
    []
  );
  const pick = (next: CporDimPick | null) => {
    setTarget(next);
    const id = next ? String(next.id) : '';
    if (entity === 'product') bulk.setBulkProductId(id);
    else if (entity === 'customer') bulk.setBulkCustomerId(id);
    else bulk.setBulkDistributorId(id);
  };

  const ok = Number(bulk.previewData?.totals?.ok_count ?? 0);
  const { title, verb } = DIALOG[action] ?? DIALOG.ignore;
  const parts = [ok ? `${verb} ${ok}` : null, mapExisting.size ? `map ${mapExisting.size} to existing` : null];
  const applyLabel = parts.filter(Boolean).join(' and ') || 'Nothing to do';

  const section = (
    <StewardBulkSection
      bulk={bulk}
      plan={NO_PLAN}
      showApplyAllDialog={false}
      previewMaxWidth="md"
      testIds={CPOR_BULK_CONFIG.bulkTestIds}
      formatProposedLabel={CPOR_BULK_CONFIG.formatBulkProposedLabel}
      formatAliasEvidence={CPOR_BULK_CONFIG.formatBulkAliasEvidence}
      title={title}
      applyLabel={applyLabel.charAt(0).toUpperCase() + applyLabel.slice(1)}
      applyDisabled={ok + mapExisting.size === 0}
      onPreviewClose={previewAtOnce ? onClose : undefined}
      renderPreview={(preview) => (
        <PreviewList
          preview={preview}
          mapExisting={mapExisting}
          onMapExisting={(which, on) => setMapExisting((prev) => {
            const next = new Set(prev);
            which.forEach((id) => (on ? next.add(id) : next.delete(id)));
            return next;
          })}
        />
      )}
    />
  );

  if (previewAtOnce) {
    return (
      <>
        {bulk.bulkPreview.isPending ? <Typography variant="body2">Checking…</Typography> : null}
        {bulk.bulkPreview.isError ? (
          <Alert severity="error" onClose={onClose}>
            {bulk.bulkPreview.error instanceof Error ? bulk.bulkPreview.error.message : 'The preview could not be read.'}
          </Alert>
        ) : null}
        {section}
      </>
    );
  }

  return (
    <>
      <StewardBulkActionInlineForm
        bulk={bulk}
        actions={actions}
        actionLabels={ACTION_LABELS}
        actionFieldLabel="Action"
        regions={regions.data ?? []}
        channels={channels.data ?? []}
        onCancel={onClose}
        testIds={CPOR_BULK_CONFIG.bulkTestIds}
        allowRawToken={false}
        applyInPreviewOnly
        previewLabel="Preview"
        previewDisabled={!rows.length}
        title={rows.length === 1 ? rows[0]!.token : `${rows.length} names ticked`}
        hint={rows.length ? null : <Alert severity="info">Tick the names in the list first.</Alert>}
        renderTargetField={(chosen) =>
          entity && chosen === CPOR_MAP_ACTION[entity] ? (
            <EntitySearchAutocomplete<CporDimPick>
              label={`Map ${rows.length === 1 ? 'this name' : 'the ticked names'} to…`}
              value={target}
              onChange={pick}
              fetchOptions={fetchTargets}
              getOptionLabel={cporDimLabel}
              size="small"
            />
          ) : null}
        renderPreferredDistributorField={() => (
          <EntitySearchAutocomplete<CporDimPick>
            label="Preferred distributor (optional)"
            value={preferred}
            onChange={(next) => {
              setPreferred(next);
              bulk.setBulkPreferredDistributorId(next ? String(next.id) : '');
            }}
            fetchOptions={fetchDistributors}
            getOptionLabel={cporDimLabel}
            size="small"
          />
        )}
        extraFields={(
          <>
            {action.startsWith('create_') && rows.length ? (
              <Stack spacing={1} sx={{ maxHeight: 280, overflowY: 'auto', pt: 0.75 }}>
                {rows.map((r) => (
                  <TextField
                    key={r.id}
                    size="small"
                    fullWidth
                    label={`Name for ${r.token}`}
                    placeholder={r.token}
                    value={names[r.id] ?? r.token}
                    onChange={(e) => setNames((prev) => ({ ...prev, [r.id]: e.target.value }))}
                  />
                ))}
              </Stack>
            ) : null}
            {mayCreate && (action === 'map_customer' || action === 'map_distributor') ? (
              <FormControlLabel
                control={<Checkbox checked={remember} onChange={(_, on) => setRemember(on)} />}
                label="Remember for future imports from this source"
              />
            ) : null}
            {!mayCreate && entity !== 'product' ? (
              <Typography variant="caption" color="text.secondary">
                Creating a new {entity} needs a steward or an admin.
              </Typography>
            ) : null}
          </>
        )}
      />
      {section}
    </>
  );
}

const DONE: Record<NonNullable<CporBulkResult['outcome']>, string> = {
  mapped: 'Mapped',
  created: 'Created and mapped',
  ignored: 'Ignored',
  restored: 'Brought back',
};

/** "Created and mapped 3, mapped 1. 2 skipped." */
export function cporBulkTitle(results: CporBulkResult[]): string {
  const counts = new Map<string, number>();
  for (const r of results) if (r.ok && r.outcome) counts.set(DONE[r.outcome], (counts.get(DONE[r.outcome]) ?? 0) + 1);
  const done = [...counts].map(([what, n], i) => `${i ? what.toLowerCase() : what} ${n}`).join(', ');
  const skipped = results.filter((r) => !r.ok).length;
  return [done ? `${done}.` : 'Nothing was changed.', skipped ? `${skipped} skipped.` : null].filter(Boolean).join(' ');
}

export function cporBulkResultRows(
  results: CporBulkResult[],
  mapTo: ((r: CporBulkResult) => void) | null
): StewardBulkResultRow[] {
  return results.map((r) => ({
    key: String(r.candidate_id),
    name: r.token ?? `#${r.candidate_id}`,
    problem: r.ok ? null : r.detail ?? 'Not done.',
    detail: r.ok
      ? [r.target_label && r.target_label !== r.token ? `→ ${r.target_label}` : null, r.detail].filter(Boolean).join('. ') || null
      : null,
    action: !r.ok && r.existing && mapTo
      ? { label: `Map to the existing ${r.existing.name}`, onClick: () => mapTo(r) }
      : null,
  }));
}
