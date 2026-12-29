import { currencyCodes } from '@/features/settings/localeCatalog';

/** Every ISO 4217 code Intl can name. The old short list is not a tenant currency. */
export const COMMON_SKU_COST_ISO_CODES = currencyCodes();

/** Select value when user enters a custom ISO code. */
export const SKU_COST_CURRENCY_OTHER = '__other__';

export function isCommonSkuCostIso(code: string): boolean {
  const u = (code || '').trim().toUpperCase();
  return (COMMON_SKU_COST_ISO_CODES as readonly string[]).includes(u);
}

/** Split stored DB currency into MUI Select value + optional "other" text field. */
export function splitCostCurrencyForSelect(stored: string | null | undefined): {
  selectValue: string;
  otherIso: string;
} {
  const u = (stored || 'USD').trim().toUpperCase();
  if (isCommonSkuCostIso(u)) return { selectValue: u, otherIso: '' };
  return { selectValue: SKU_COST_CURRENCY_OTHER, otherIso: u };
}

/** Resolved ISO code from select + other field. */
export function resolveCostCurrencyFromSelect(selectValue: string, otherIso: string): string {
  if (selectValue === SKU_COST_CURRENCY_OTHER) {
    return (otherIso || '').trim().toUpperCase().slice(0, 8);
  }
  return (selectValue || 'USD').trim().toUpperCase().slice(0, 8);
}
