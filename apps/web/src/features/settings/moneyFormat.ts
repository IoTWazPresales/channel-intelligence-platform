/**
 * Money text for the tenant's formatting locale and a currency code.
 * Symbols and grouping come from Intl.NumberFormat. There is no stand-in locale.
 */

import { useSyncExternalStore } from 'react';

export type MoneyFormatState = {
  locale: string | null;
  primaryCurrency: string | null;
};

let state: MoneyFormatState = { locale: null, primaryCurrency: null };
const listeners = new Set<() => void>();

/** Intl throws on a structurally invalid tag. A bad saved locale must not crash a page. */
function usableLocale(locale: string | null): string | null {
  if (!locale) return null;
  try {
    if (Intl.NumberFormat.supportedLocalesOf([locale]).length === 0) return null;
    new Intl.NumberFormat(locale).format(0);
    return locale;
  } catch {
    return null;
  }
}

export function setMoneyFormat(next: MoneyFormatState): void {
  const locale = usableLocale(next.locale?.trim() || null);
  const primaryCurrency = next.primaryCurrency?.trim().toUpperCase() || null;
  if (state.locale === locale && state.primaryCurrency === primaryCurrency) return;
  state = { locale, primaryCurrency };
  listeners.forEach((listener) => listener());
}

export function moneyFormat(): MoneyFormatState {
  return state;
}

export function subscribeMoneyFormat(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** Re-renders the caller when the tenant locale or primary currency arrives or changes. */
export function useMoneyFormat(): MoneyFormatState {
  return useSyncExternalStore(subscribeMoneyFormat, moneyFormat, moneyFormat);
}

export function currencyNarrowSymbol(currency: string, locale: string): string {
  try {
    const parts = new Intl.NumberFormat(locale, {
      style: 'currency',
      currency,
      currencyDisplay: 'narrowSymbol',
    }).formatToParts(0);
    return parts.find((part) => part.type === 'currency')?.value ?? currency;
  } catch (error) {
    if (!(error instanceof RangeError)) throw error;
    return currency;
  }
}

function ungrouped(amount: number, digits: number): string {
  if (digits <= 0) return String(Math.round(amount));
  return amount.toFixed(digits);
}

export function formatMoneyAmount(
  amount: number | null | undefined,
  currency: string | null | undefined,
  options?: { digits?: number; compact?: boolean; locale?: string | null },
): string {
  if (amount == null || Number.isNaN(amount)) return '—';
  const locale = options && 'locale' in options ? options.locale : state.locale;
  const code = (currency ?? '').trim().toUpperCase();
  const digits = options?.digits ?? (options?.compact ? 1 : 2);
  const plain = () => {
    const body = ungrouped(amount, options?.compact ? 0 : digits);
    return code ? `${code} ${body}` : body;
  };
  if (!locale) return plain();
  try {
    if (!code) {
      return new Intl.NumberFormat(locale, {
        notation: options?.compact ? 'compact' : 'standard',
        compactDisplay: 'short',
        maximumFractionDigits: options?.compact ? 1 : digits,
      }).format(amount);
    }
    return new Intl.NumberFormat(locale, {
      style: 'currency',
      currency: code,
      currencyDisplay: 'narrowSymbol',
      notation: options?.compact ? 'compact' : 'standard',
      compactDisplay: 'short',
      minimumFractionDigits: options?.compact ? 0 : digits,
      maximumFractionDigits: digits,
    }).format(amount);
  } catch (error) {
    if (!(error instanceof RangeError)) throw error;
    return plain();
  }
}

export function formatGroupedInt(value: number, locale: string | null = state.locale): string {
  if (!locale) return String(Math.round(value));
  try {
    return new Intl.NumberFormat(locale, { maximumFractionDigits: 0 }).format(value);
  } catch (error) {
    if (!(error instanceof RangeError)) throw error;
    return String(Math.round(value));
  }
}

/** The FX rate is a ratio. The code is the tenant primary currency when one is set. */
export function declaredCaseRatePhrase(roe: number): string {
  const rate = roe.toFixed(2);
  const code = state.primaryCurrency;
  return code ? `at declared case rate ${code} ${rate}` : `at declared case rate ${rate}`;
}
