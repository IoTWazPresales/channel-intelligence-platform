'use client';

import { Alert, Box, Button, Checkbox, MenuItem, Stack, TextField, Typography } from '@mui/material';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { useMemo, useState } from 'react';

import { confidenceBandLabel } from '@/features/import-steward/confidenceBand';
import { safeDisplayError } from '@/lib/api';

import { chooseCporProductVersions, fetchCporProductVersions, type CporVersionChoiceInput } from './cporHistoricalImportApi';
import {
  CPOR_HISTORICAL_STEWARD_CONFIG,
  type CporVersionLevel,
  type CporVersionProduct,
  type CporVersionRow,
} from './cporHistoricalSteward.config';
import { count, formatDay, LEVELS, LevelChip } from './CporProductVersions';

const FIRST_PRODUCTS = 4;

export const productLabel = (p: Pick<CporVersionProduct, 'part_number' | 'name'>) =>
  p.part_number && p.part_number !== p.name ? `${p.part_number} · ${p.name}` : p.name;

const suggested = (r: CporVersionRow) => (r.level !== 'low' ? r.product_id : null);
const rowsIn = (rows: CporVersionRow[]) => rows.reduce((n, r) => n + r.row_count, 0);
const othersThan = (rows: CporVersionRow[], productId: number) =>
  rowsIn(rows.filter((r) => suggested(r) != null && suggested(r) !== productId));

function ProductPick({
  label, products, value, disabled, testId, onChange,
}: {
  label: string;
  products: CporVersionProduct[];
  value: number | '';
  disabled: boolean;
  testId: string;
  onChange: (id: number) => void;
}) {
  return (
    <TextField
      select
      size="small"
      fullWidth
      label={label}
      value={value}
      disabled={disabled}
      onChange={(e) => onChange(Number(e.target.value))}
      SelectProps={{ SelectDisplayProps: { 'data-testid': testId } as object }}
    >
      {products.map((p) => (
        <MenuItem key={p.product_id} value={p.product_id} sx={{ whiteSpace: 'normal' }}>{productLabel(p)}</MenuItem>
      ))}
    </TextField>
  );
}

function ProductLine({ product: p }: { product: CporVersionProduct }) {
  return (
    <Box
      sx={{ p: 1.25, borderBottom: 1, borderColor: 'divider', overflowWrap: 'anywhere', '&:last-child': { borderBottom: 0 } }}
      data-testid={`cpor-shared-product-${p.product_id}`}
    >
      <Typography variant="body2">
        <strong>{p.part_number || p.name}</strong> · EAN {p.ean ?? 'not set'}
      </Typography>
      <Typography variant="body2">
        {p.rows
          ? `Suggested for ${count(p.rows, 'row')} of ${count(p.customers, 'customer')}: ${p.high} High, ${p.medium} Medium`
          : 'Suggested for no row'}
        {p.saved_rows ? ` · ${count(p.saved_rows, 'row')} saved already` : ''}
      </Typography>
      {p.differs.length ? (
        <Typography variant="caption" color="text.secondary" component="div">
          {p.differs.map((d) => `${d.field}: ${d.value}`).join(' · ')}
        </Typography>
      ) : null}
    </Box>
  );
}

/** The rows one by one, for who wants to check or split them. Closed until asked for. */
function RowsPerCustomer({
  rows, products, busy, onChoose,
}: {
  rows: CporVersionRow[];
  products: CporVersionProduct[];
  busy: boolean;
  onChoose: (rows: CporVersionRow[], productId: number) => void;
}) {
  const [customer, setCustomer] = useState('');
  const [level, setLevel] = useState<CporVersionLevel | 'all'>('all');
  const [ticked, setTicked] = useState<ReadonlySet<number>>(() => new Set());
  const [productId, setProductId] = useState<number | ''>('');
  const names = useMemo(() => new Map(products.map((p) => [p.product_id, p.part_number || p.name])), [products]);
  const needle = customer.trim().toLowerCase();
  const shown = rows.filter((r) =>
    (level === 'all' || r.level === level) && (!needle || (r.customer ?? 'No customer').toLowerCase().includes(needle)));
  // What is filtered out of sight is not saved.
  const chosen = shown.filter((r) => ticked.has(r.key));
  const all = shown.length > 0 && chosen.length === shown.length;
  const others = productId === '' ? 0 : othersThan(chosen, productId);

  return (
    <Stack spacing={1} data-testid="cpor-shared-rows">
      <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1}>
        <TextField size="small" fullWidth label="Filter by customer" value={customer}
          onChange={(e) => setCustomer(e.target.value)} />
        <TextField select size="small" label="Level" value={level} sx={{ minWidth: 130 }}
          onChange={(e) => setLevel(e.target.value as CporVersionLevel | 'all')}
          SelectProps={{ SelectDisplayProps: { 'data-testid': 'cpor-shared-level' } as object }}>
          <MenuItem value="all">All levels</MenuItem>
          {LEVELS.map((l) => <MenuItem key={l} value={l}>{l === 'low' ? 'No suggestion' : confidenceBandLabel(l)}</MenuItem>)}
        </TextField>
      </Stack>
      <Stack direction="row" alignItems="center">
        <Checkbox size="small" checked={all} indeterminate={chosen.length > 0 && !all} disabled={busy || !shown.length}
          onChange={() => setTicked(all ? new Set() : new Set(shown.map((r) => r.key)))}
          inputProps={{ 'aria-label': 'Tick all rows shown' }} />
        <Typography variant="body2">{count(rowsIn(shown), 'row')} shown, {rowsIn(chosen)} ticked</Typography>
      </Stack>
      <Box sx={{ maxHeight: 360, overflowY: 'auto', border: 1, borderColor: 'divider', borderRadius: 1 }}>
        {shown.map((r) => (
          <Stack key={r.key} direction="row" alignItems="flex-start" sx={{ borderBottom: 1, borderColor: 'divider', py: 0.75, pr: 1 }}>
            <Checkbox size="small" checked={ticked.has(r.key)} disabled={busy}
              inputProps={{ 'aria-label': `Tick ${r.customer || 'No customer'}, ${formatDay(r.start)} to ${formatDay(r.end)}` }}
              onChange={(_, on) => setTicked((prev) => {
                const next = new Set(prev);
                if (on) next.add(r.key);
                else next.delete(r.key);
                return next;
              })} />
            <Box sx={{ minWidth: 0, flexGrow: 1, overflowWrap: 'anywhere' }}>
              <Stack direction="row" spacing={1} justifyContent="space-between" alignItems="center">
                <Typography variant="body2" sx={{ fontWeight: 600, minWidth: 0 }}>
                  {r.customer || 'No customer'}{r.customer_matched ? '' : ' (not matched)'}
                </Typography>
                <LevelChip level={r.level} />
              </Stack>
              <Typography variant="caption" color="text.secondary" component="div">
                {r.distributor || 'No distributor'}{r.distributor_matched ? '' : ' (not matched)'} ·{' '}
                {formatDay(r.start)} to {formatDay(r.end)} · {count(r.row_count, 'row')}
              </Typography>
              {suggested(r) != null ? (
                <Typography variant="body2">→ {names.get(suggested(r)!) ?? `#${suggested(r)}`}</Typography>
              ) : null}
              <Typography variant="caption" component="div">{r.reason}</Typography>
            </Box>
          </Stack>
        ))}
        {shown.length ? null : <Typography variant="body2" sx={{ p: 1.25 }}>No row fits this filter.</Typography>}
      </Box>
      <ProductPick label="Version for the ticked rows" products={products} value={productId} disabled={busy}
        testId="cpor-shared-ticked-pick" onChange={setProductId} />
      {others ? (
        <Typography variant="body2" color="warning.main">
          {count(others, 'ticked row')} {others === 1 ? 'has' : 'have'} a suggestion for another version.
        </Typography>
      ) : null}
      <Button size="small" variant="outlined" disabled={busy || !chosen.length || productId === ''}
        onClick={() => productId !== '' && onChoose(chosen, productId)} data-testid="cpor-shared-save-ticked">
        Use this version for {count(rowsIn(chosen), 'ticked row')}
      </Button>
    </Stack>
  );
}

/**
 * A name several products share: what the products are, one click for everything with a suggestion,
 * one for the rest, and the single rows for who wants them.
 */
export function CporSharedName({
  importJobId,
  token,
  listReadAt = 0,
  busy,
  onSave,
  onUseForAll,
}: {
  importJobId: number;
  token: string;
  /** When the list was read: a new list can mean new suggestions here. */
  listReadAt?: number;
  busy: boolean;
  /** Runs the save. ``whole``: no row of the name stays open. */
  onSave: (whole: boolean, save: () => Promise<unknown>) => void;
  /** One product for every open row: the caller shows what that means before it saves. */
  onUseForAll: (productId: number) => void;
}) {
  const [saved, setSaved] = useState<ReadonlyMap<number, number>>(() => new Map());
  const [error, setError] = useState<string | null>(null);
  const [allProducts, setAllProducts] = useState(false);
  const [showRows, setShowRows] = useState(false);
  const [showForAll, setShowForAll] = useState(false);
  const [restPick, setRestPick] = useState<number | null>(null);
  const [allPick, setAllPick] = useState<number | null>(null);
  const query = useQuery({
    queryKey: [...CPOR_HISTORICAL_STEWARD_CONFIG.candidatesRootQueryKey(importJobId), 'versions', token, listReadAt],
    queryFn: ({ signal }) => fetchCporProductVersions(importJobId, token, signal),
    refetchOnWindowFocus: false,
    placeholderData: keepPreviousData,
  });
  const { data } = query;
  // Rows saved here are done at once: nobody waits for the list to be read again.
  const readAt = query.isPlaceholderData ? 0 : query.dataUpdatedAt;
  const rows = useMemo(
    () => (data?.rows ?? [])
      .filter((r) => !r.line_ids.some((id) => (saved.get(id) ?? 0) > readAt))
      .sort((a, b) => LEVELS.indexOf(b.level) - LEVELS.indexOf(a.level)),
    [data, saved, readAt]
  );
  if (query.isLoading) return <Typography variant="body2">Reading sales, stock and shipments…</Typography>;
  if (!data) return <Alert severity="error">{safeDisplayError(query.error)}</Alert>;

  const products = data.products;
  const withSuggestion = rows.filter((r) => suggested(r) != null);
  const rest = rows.filter((r) => suggested(r) == null);
  const restProduct = restPick ?? data.most_suggested ?? '';
  const allProduct = allPick ?? data.most_suggested ?? '';
  const counted = products.filter((p) => p.rows || p.saved_rows).length;
  const shownProducts = allProducts ? products : products.slice(0, Math.max(FIRST_PRODUCTS, Math.min(counted, 8)));

  const choose = (chosen: CporVersionRow[], productOf: (r: CporVersionRow) => number) => {
    const choices = new Map<number, CporVersionChoiceInput>();
    for (const r of chosen) {
      const product_id = productOf(r);
      const choice = choices.get(product_id) ?? { token, product_id, line_ids: [], other_rows: 0 };
      choice.line_ids.push(...r.line_ids);
      choice.other_rows = (choice.other_rows ?? 0) + othersThan([r], product_id);
      choices.set(product_id, choice);
    }
    setError(null);
    onSave(chosen.length === rows.length, async () => {
      try {
        await chooseCporProductVersions({ jobId: importJobId, choices: [...choices.values()] });
      } catch (e) {
        setError(safeDisplayError(e));
        throw e;
      }
      const at = Date.now();
      setSaved((prev) => new Map([...prev, ...chosen.flatMap((r) => r.line_ids.map((id) => [id, at] as const))]));
    });
  };

  return (
    <Stack spacing={1.5} data-testid="cpor-shared-name">
      <Box>
        <Typography variant="subtitle2">{count(products.length, 'product')} share this name</Typography>
        <Typography variant="caption" color="text.secondary">
          The right one can differ per customer, distributor and dates. {count(rowsIn(rows), 'row')} open,{' '}
          {rest.length ? `${rowsIn(rest)} without a suggestion.` : 'all with a suggestion.'}
        </Typography>
      </Box>
      <Box sx={{ border: 1, borderColor: 'divider', borderRadius: 1, maxHeight: 340, overflowY: 'auto' }}>
        {shownProducts.map((p) => <ProductLine key={p.product_id} product={p} />)}
      </Box>
      {products.length > shownProducts.length || allProducts ? (
        <Button size="small" sx={{ alignSelf: 'flex-start' }} onClick={() => setAllProducts(!allProducts)}>
          {allProducts ? 'Show fewer products' : `Show all ${products.length} products`}
        </Button>
      ) : null}
      {error ? <Alert severity="error">{error}</Alert> : null}

      {withSuggestion.length ? (
        <Button variant="contained" disabled={busy} data-testid="cpor-shared-accept-all"
          onClick={() => choose(withSuggestion, (r) => suggested(r)!)}>
          Accept all suggestions ({count(rowsIn(withSuggestion), 'row')})
        </Button>
      ) : null}
      {rest.length ? (
        <Stack spacing={1} data-testid="cpor-shared-rest">
          <Typography variant="body2">
            {count(rowsIn(rest), 'row')} {rowsIn(rest) === 1 ? 'has' : 'have'} no clear history.{' '}
            {data.most_suggested ? 'The version suggested most often is chosen.' : 'Pick a version for them.'}
          </Typography>
          <ProductPick label="Version for the remaining rows" products={products} value={restProduct} disabled={busy}
            testId="cpor-shared-rest-pick" onChange={setRestPick} />
          <Button variant={withSuggestion.length ? 'outlined' : 'contained'} disabled={busy || restProduct === ''}
            onClick={() => restProduct !== '' && choose(rest, () => restProduct)} data-testid="cpor-shared-save-rest">
            Use one version for the remaining {count(rowsIn(rest), 'row')}
          </Button>
        </Stack>
      ) : null}

      <Button size="small" sx={{ alignSelf: 'flex-start' }} aria-expanded={showRows}
        onClick={() => setShowRows(!showRows)} data-testid="cpor-shared-toggle-rows">
        {showRows ? 'Hide' : 'Show'} the rows per customer and period ({rowsIn(rows)})
      </Button>
      {showRows ? (
        <RowsPerCustomer rows={rows} products={products} busy={busy}
          onChoose={(chosen, productId) => choose(chosen, () => productId)} />
      ) : null}

      <Button size="small" sx={{ alignSelf: 'flex-start' }} aria-expanded={showForAll} disabled={busy}
        onClick={() => setShowForAll(!showForAll)} data-testid="cpor-shared-for-all">
        Use one version for all open rows…
      </Button>
      {showForAll ? (
        <Stack spacing={1}>
          <ProductPick label="Version for all open rows" products={products} value={allProduct} disabled={busy}
            testId="cpor-shared-all-pick" onChange={setAllPick} />
          <Button size="small" variant="outlined" disabled={busy || allProduct === ''}
            onClick={() => allProduct !== '' && onUseForAll(allProduct)} data-testid="cpor-shared-for-all-check">
            Check what this changes…
          </Button>
        </Stack>
      ) : null}
    </Stack>
  );
}
