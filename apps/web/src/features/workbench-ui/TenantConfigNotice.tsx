'use client';

import Alert from '@mui/material/Alert';
import Link from '@mui/material/Link';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import NextLink from 'next/link';
import { useSyncExternalStore } from 'react';

import { safeDisplayError } from '@/lib/api';

/**
 * Sentences for API codes the server already returns. A code with no sentence
 * is shown in words so the page still says what is missing.
 */
const SENTENCE: Record<string, string> = {
  currency_not_configured: 'Currency is not set.',
  reporting_timezone_not_configured: 'Reporting timezone is not set.',
  formatting_locale_not_configured: 'Number locale is not set.',
  vat_rate_not_configured: 'VAT rate is not set.',
  business_calendar_not_configured: 'Business calendar is not set.',
  business_calendar_day_not_covered: 'The business calendar does not cover the reporting day.',
  profit_reservation_margins_not_configured: 'Company margins for support comparisons are not set.',
  customer_terms_not_configured: 'This customer has no saved margin and rebate, so a case line has no dealer margin.',
  channel_not_configured: 'No channel is saved for this tenant.',
  promotion_type_not_configured: 'No promotion type is saved for this tenant.',
};

const REQUIRED: Record<string, string> = {
  channel_required: 'Choose a channel.',
  promotion_type_required: 'Choose a promotion type.',
};

/** Codes that are fixed somewhere other than Settings. */
const FIX_AT: Record<string, { href: string; label: string }> = {
  customer_terms_not_configured: { href: '/admin/customer-commercial-terms', label: 'Open Terms & assumptions' },
};

const SETTINGS = { href: '/settings', label: 'Open Settings' };

/** Optional settings. The page-wide notice does not ask for them; a screen that needs one still can. */
const OPTIONAL = new Set(['profit_reservation_margins_not_configured']);

const CODE_KEY = /^[a-z0-9_]+_not_configured$/;

export function configNoticeSentence(code: string): string {
  return SENTENCE[code] ?? `${code.replaceAll('_', ' ')}.`;
}

function codesInText(text: string, found: Set<string>): void {
  for (const match of text.matchAll(/[a-z0-9_]+_not_configured/g)) {
    const code = match[0];
    const start = match.index ?? 0;
    const before = start > 0 ? text[start - 1] : '';
    const after = text[start + code.length] ?? '';
    if (before && /[a-z0-9_]/.test(before)) continue;
    if (after && /[a-z0-9_]/.test(after)) continue;
    found.add(code);
  }
}

/** Top-level flags and error text only. Nested rows are not scanned. */
export function notConfiguredCodes(value: unknown): string[] {
  const found = new Set<string>();
  if (typeof value === 'string') codesInText(value, found);
  else if (value instanceof Error) codesInText(value.message, found);
  else if (value && typeof value === 'object' && !Array.isArray(value)) {
    for (const [key, child] of Object.entries(value as Record<string, unknown>)) {
      if (child === true && CODE_KEY.test(key)) found.add(key);
      else if (typeof child === 'string') codesInText(child, found);
    }
  }
  return [...found].sort();
}

export function userFacingError(error: unknown): string {
  const codes = notConfiguredCodes(error);
  if (codes.length) return codes.map(configNoticeSentence).join(' ');
  const text = safeDisplayError(error);
  for (const [code, sentence] of Object.entries(REQUIRED)) {
    if (text.includes(code)) return sentence;
  }
  return text;
}

export function TenantConfigNotice({ codes }: { codes: string[] }) {
  if (codes.length === 0) return null;
  const fixes = [...new Set(codes.map((code) => FIX_AT[code] ?? SETTINGS))];
  return (
    <Alert severity="info" data-testid="tenant-config-notice" sx={{ mx: 2, mt: 1 }}>
      {codes.map((code) => configNoticeSentence(code)).join(' ')}{' '}
      {fixes.map((fix) => (
        <Link key={fix.href} component={NextLink} href={fix.href} sx={{ mr: 1.5 }}>
          {fix.label}
        </Link>
      ))}
    </Alert>
  );
}

const snapshots = new WeakMap<QueryClient, string>();

/**
 * How many mounted useMutation observers each mutation has. The field on the
 * mutation is private, so this counts observerAdded / observerRemoved.
 * The watch stays on the QueryClient, not on the notice component: a remount
 * still hears the observer leaving, and a cached mutation with no observer
 * is not shown.
 */
const mutationObservers = new WeakMap<object, number>();
const watchedClients = new WeakSet<QueryClient>();

function rememberMutation(mutation: object, delta: number): void {
  mutationObservers.set(mutation, Math.max(0, (mutationObservers.get(mutation) ?? 0) + delta));
}

function ensureMutationWatch(client: QueryClient): void {
  if (watchedClients.has(client)) return;
  watchedClients.add(client);
  client.getMutationCache().subscribe((event) => {
    const mutation = event.mutation;
    if (mutation && event.type === 'observerAdded') rememberMutation(mutation, 1);
    else if (mutation && event.type === 'observerRemoved') rememberMutation(mutation, -1);
  });
}

function subscribeMutations(client: QueryClient, onChange: () => void): () => void {
  ensureMutationWatch(client);
  return client.getMutationCache().subscribe(() => onChange());
}

function observedKey(client: QueryClient): string {
  const found = new Set<string>();
  for (const query of client.getQueryCache().getAll()) {
    if (query.getObserversCount() === 0) continue;
    for (const code of notConfiguredCodes(query.state.data)) found.add(code);
    for (const code of notConfiguredCodes(query.state.error)) found.add(code);
  }
  for (const mutation of client.getMutationCache().getAll()) {
    if ((mutationObservers.get(mutation) ?? 0) === 0) continue;
    for (const code of notConfiguredCodes(mutation.state.error)) found.add(code);
  }
  return [...found].filter((code) => !OPTIONAL.has(code)).sort().join('|');
}

function snapshot(client: QueryClient): string {
  const key = observedKey(client);
  const prev = snapshots.get(client);
  if (prev === key) return prev;
  snapshots.set(client, key);
  return key;
}

/** One notice for every page whose current query or on-screen mutation reports a missing setting. */
export function ObservedTenantConfigNotice() {
  const client = useQueryClient();
  ensureMutationWatch(client);
  const key = useSyncExternalStore(
    (onChange) => {
      const unsubQuery = client.getQueryCache().subscribe(onChange);
      const unsubMutation = subscribeMutations(client, onChange);
      return () => {
        unsubQuery();
        unsubMutation();
      };
    },
    () => snapshot(client),
    () => '',
  );
  return <TenantConfigNotice codes={key ? key.split('|') : []} />;
}
