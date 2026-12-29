'use client';

import { Alert, Button, Dialog, DialogActions, DialogContent, DialogTitle, MenuItem, Stack, TextField } from '@mui/material';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';

import { currencyCodes } from '@/features/settings/localeCatalog';
import { apiPatch, apiPost } from '@/lib/api';

import { VALUES, refreshAfterSave, type SkuValues } from './quarterValues';

type Product = { id: number; sku: string; name?: string };
type Props = { product: Product; row?: SkuValues; onClose: () => void };

const FIELDS = [
  { key: 'controlled_cost_amount', label: 'PM cost', share: false },
  { key: 'landed_cost_amount', label: 'Landed cost (shown, not in the margin)', share: false },
  { key: 'fx_plan_currency_per_cost_currency', label: 'Exchange rate', share: false },
  { key: 'vat_rate_pct', label: 'VAT %', share: true },
  { key: 'reserve_total_pct', label: 'Reserve %', share: true },
  { key: 'promo_reserve_split_pct', label: 'Promotion share of the reserve %', share: true },
] as const;

/** Last year's quarters up to next year's, for a value typed for one product. */
export function quartersAround(now: Date = new Date()): string[] {
  const from = now.getFullYear() * 4 + Math.floor(now.getMonth() / 3);
  return Array.from({ length: 9 }, (_, i) => from + 4 - i).map((q) => `${Math.floor(q / 4)}Q${(q % 4) + 1}`);
}

/** One product's values for one quarter. A save is a new version; an empty field is unknown. */
export function SkuValuesDialog({ product, row, onClose }: Props) {
  const qc = useQueryClient();
  // Values without a quarter stay: past quarters use them. Saving them asks for a quarter.
  const edits = row != null && row.period_label != null;
  const [quarter, setQuarter] = useState(row?.period_label ?? '');
  const [currency, setCurrency] = useState(row?.controlled_cost_currency_code ?? '');
  const [text, setText] = useState<Record<string, string>>(() =>
    Object.fromEntries(
      FIELDS.map(({ key, share }) => {
        const value = row?.[key];
        return [key, value == null ? '' : String(share ? Number((value * 100).toFixed(4)) : value)];
      }),
    ),
  );

  const values: Record<string, number | null> = {};
  const wrong: Record<string, string> = {};
  for (const { key, share } of FIELDS) {
    const typed = text[key].trim().replace(',', '.');
    const n = typed === '' ? null : Number(typed);
    if (n != null && !(share ? n >= 0 && n <= 100 : n > 0)) wrong[key] = share ? '0 to 100' : 'Above 0';
    values[key] = n != null && share ? n / 100 : n;
  }
  const needsCurrency =
    !currency &&
    [values.controlled_cost_amount, values.landed_cost_amount, values.fx_plan_currency_per_cost_currency].some((v) => v != null);

  const save = useMutation({
    mutationFn: () => {
      const body = { ...values, controlled_cost_currency_code: currency || null };
      return edits
        ? apiPatch<SkuValues>(`${VALUES}/${row.id}`, body)
        : apiPost<SkuValues>(VALUES, { product_id: product.id, period_label: quarter, ...body });
    },
    onSuccess: () => {
      refreshAfterSave(qc);
      onClose();
    },
  });

  return (
    <Dialog open onClose={() => !save.isPending && onClose()} fullWidth maxWidth="xs">
      <DialogTitle>Cost and reserve for {product.sku}</DialogTitle>
      <DialogContent>
        <Stack spacing={1.5} sx={{ pt: 1 }}>
          {edits ? (
            <TextField size="small" label="Quarter" value={quarter} disabled helperText={row.customer_name ? `Only ${row.customer_name}` : undefined} />
          ) : (
            <TextField select size="small" label="Quarter" value={quarter} onChange={(e) => setQuarter(e.target.value)}>
              {quartersAround().map((q) => (
                <MenuItem key={q} value={q}>
                  {q}
                </MenuItem>
              ))}
            </TextField>
          )}
          <TextField
            select
            size="small"
            label="Cost currency"
            value={currency}
            error={needsCurrency}
            helperText={needsCurrency ? 'Choose the currency of the cost and exchange rate' : undefined}
            onChange={(e) => setCurrency(e.target.value)}
            data-testid="sku-values-currency"
          >
            <MenuItem value="">Not known</MenuItem>
            {[...new Set([...(currency ? [currency] : []), ...currencyCodes()])].map((c) => (
              <MenuItem key={c} value={c}>
                {c}
              </MenuItem>
            ))}
          </TextField>
          {FIELDS.map(({ key, label }) => (
            <TextField
              key={key}
              size="small"
              label={label}
              value={text[key]}
              onChange={(e) => setText({ ...text, [key]: e.target.value })}
              error={Boolean(wrong[key])}
              helperText={wrong[key]}
              inputProps={{ inputMode: 'decimal' }}
            />
          ))}
          {save.isError ? (
            <Alert severity="error">Not saved. {save.error instanceof Error ? save.error.message : 'Try again.'}</Alert>
          ) : null}
        </Stack>
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose} disabled={save.isPending}>
          Cancel
        </Button>
        <Button
          variant="contained"
          disabled={!quarter || needsCurrency || Object.keys(wrong).length > 0 || Object.values(values).every((v) => v == null) || save.isPending}
          onClick={() => save.mutate()}
        >
          {save.isPending ? 'Saving…' : 'Save'}
        </Button>
      </DialogActions>
    </Dialog>
  );
}
