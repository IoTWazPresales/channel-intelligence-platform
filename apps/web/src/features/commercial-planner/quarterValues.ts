import type { QueryClient } from '@tanstack/react-query';

/** Costs and reserves per product and quarter, as the API returns them. An empty value is unknown. */

export const VALUES = '/api/v1/commercial-planner/sku-assumptions';

export type QuarterCustomer = { customer_id: number; customer_name: string; products: number; missing: number };
export type Quarter = { period_label: string; products: number; missing: number; customers: QuarterCustomer[] };

export type SkuValues = {
  id: number;
  product_id: number;
  product_sku: string;
  product_name: string;
  /** `null`: saved before values had a quarter. */
  period_label: string | null;
  customer_id: number | null;
  customer_name: string | null;
  controlled_cost_amount: number | null;
  controlled_cost_currency_code: string | null;
  /** Shown beside the PM cost, never in the margin. */
  landed_cost_amount: number | null;
  vat_rate_pct: number | null;
  fx_plan_currency_per_cost_currency: number | null;
  reserve_total_pct: number | null;
  promo_reserve_split_pct: number | null;
};

export type ChangedValue = {
  field: string;
  name: string;
  old: number | null;
  old_from: 'customer' | 'quarter' | 'no_quarter' | null;
  new: number;
  currency: string | null;
  old_currency: string | null;
};
export type RowStatus = 'new' | 'changed' | 'unchanged' | 'empty' | 'rejected';
export type UploadPreview = {
  period_label: string;
  customer_id: number | null;
  customer_name: string | null;
  error: string | null;
  rows: {
    row: number;
    status: RowStatus;
    product_id: number | null;
    sku: string | null;
    product_name: string | null;
    changes: ChangedValue[];
    messages: string[];
  }[];
  summary: Record<RowStatus | 'to_save', number>;
  fingerprint: string | null;
};
export type SavedUpload = {
  period_label: string;
  customer_name: string | null;
  saved_at: string;
  saved_by: string | null;
  source_file: string | null;
  products: number;
  in_use: number;
};

const SHARES = new Set(['vat_rate_pct', 'reserve_total_pct', 'promo_reserve_split_pct']);

/** "12.5%", "300 USD", "18.61" or "not known". */
export function showValue(field: string, value: number | null | undefined, currency?: string | null): string {
  if (value == null) return 'not known';
  if (SHARES.has(field)) return `${Number((value * 100).toFixed(2))}%`;
  return [Number(value.toFixed(6)), currency].filter(Boolean).join(' ');
}

/** The Costs page, open on this quarter (and customer). */
export function costsHref(period: string, customerId?: number | null): string {
  const q = new URLSearchParams({ quarter: period });
  if (customerId != null) q.set('customer', String(customerId));
  return `/costs?${q.toString()}`;
}

/** Figures that use the values are read again when they are next on screen. */
export function refreshAfterSave(qc: QueryClient): void {
  for (const queryKey of [
    ['sku-values'],
    ['commercial-planner'],
    ['commercial-plan-lines'],
    ['commercial-plan-summary'],
    ['commercial-plan-suggestions'],
    ['plan-readiness'],
    ['lineup', 'budget-position'],
  ]) {
    void qc.invalidateQueries({ queryKey });
  }
}
