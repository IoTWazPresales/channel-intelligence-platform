/**
 * CPOR uploads are Import Centre imports (Warren 11 Dec 2026). Promotions & Funding links here
 * with the right import type selected; the former own-page routes redirect to these.
 */

export const CPOR_HISTORICAL_TEMPLATE = 'cpor_historical_cases';
export const CPOR_PAYMENT_TEMPLATE = 'cpor_payment_evidence';

/** Import Centre with CPOR historical cases selected. */
export const CPOR_HISTORICAL_IMPORT_HREF = `/admin/imports?template=${CPOR_HISTORICAL_TEMPLATE}`;

/** Import Centre with CPOR payment evidence selected; `code` focuses one case ID's evidence. */
export function cporPaymentImportHref(code?: string | null): string {
  const base = `/admin/imports?template=${CPOR_PAYMENT_TEMPLATE}`;
  const c = (code ?? '').trim();
  return c ? `${base}&code=${encodeURIComponent(c)}` : base;
}
