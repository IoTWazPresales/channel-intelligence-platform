'use client';

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { useCurrentUser } from '@/features/shell/useCurrentUser';
import { apiGet, apiPost, apiPut, safeDisplayError } from '@/lib/api';

import { customersListUrl } from './listingCustomerScope';

const ROOT = '/api/v1/listing-capture/discovery';

export type ProviderId = 'ddg_html' | 'ddg_lite' | 'searxng' | 'ddgs_auto';
export type DiscoveryProvider = { id: ProviderId; label: string; needs_url: boolean };
export type DiscoveryCapabilities = {
  live_fetch: boolean;
  browser_available: boolean;
  providers: DiscoveryProvider[];
  settings: { missing: string[] };
};

export type PreviewRequest =
  | { scope: 'customer'; customer_id: number }
  | { scope: 'reporting' }
  | { scope: 'domain'; customer_id: number; domain: string }
  | { scope: 'unlinked_listings'; customer_id: number; site_key: string };

export type SiteEvidence = {
  sources?: string[];
  name_match?: { exact: boolean; customer_keys?: string[]; domain_key?: string };
  ending_match?: string | null;
  country_match?: { value: boolean; how?: string | null };
  homepage?: {
    http_status?: number | null;
    final_url?: string | null;
    title?: string | null;
    org_name?: string | null;
    match?: boolean;
  };
  product_search_hits?: {
    product_id: number;
    product_label?: string;
    query?: string;
    rank?: number;
  }[];
  robots?: string;
  redirected_from?: string;
};

export type ProductCandidate = { product_id: number; label: string };
export type PageFacts = {
  barcodes?: string[];
  models?: string[];
  stock_codes?: string[];
  brand?: string | null;
};

export type DiscoveryPage = {
  item_id: string;
  product_id: number | null;
  product_label?: string | null;
  url?: string | null;
  outcome: string;
  how?: string | null;
  reason?: string | null;
  candidates?: ProductCandidate[];
  facts?: PageFacts;
  capture?: {
    price?: number | null;
    availability?: string | null;
    seller?: string | null;
  } | null;
};

export type DiscoveryListing = DiscoveryPage & {
  listing_id: number;
  customer_id: number;
  customer_name: string;
};

export type DiscoveryCandidate = {
  item_id: string;
  domain: string;
  outcome: string;
  reason?: string | null;
  drop_reason?: string | null;
  proposed_site_key?: string;
  evidence: SiteEvidence;
};

export type DiscoveryCustomer = {
  customer_id: number;
  customer_name: string;
  reporting: boolean;
  notes: string[];
  /** Names the name search used, best first. Absent on previews made before 24 Dec 2026. */
  names_searched?: string[];
  /** Own-site candidates only: on file, email, name search, or a site that names this customer. */
  candidates: DiscoveryCandidate[];
  /** Found by product search with nothing tying them to this customer. Never saved as its site. */
  other_retailers?: DiscoveryCandidate[];
  sites: {
    domain: string;
    site_key: string;
    state: string;
    search_pattern?: { value: string | null; how: string };
    fetch?: { stopped: string | null; requests: number };
    pages: DiscoveryPage[];
  }[];
};

export type DiscoveryResult = {
  scope: PreviewRequest['scope'];
  created_at: string;
  finished_at?: string | null;
  stopped?: string | null;
  settings: {
    country: { code: string; name: string } | null;
    domain_endings: string[];
    search_providers: ProviderId[];
  };
  search: {
    status: 'ok' | 'empty' | 'unavailable' | 'off' | 'not_used';
    provider_used: string | null;
    attempts: {
      provider: string | null;
      status: string;
      http_status?: number | null;
      reason?: string | null;
    }[];
  };
  customers: DiscoveryCustomer[];
  skipped_customers?: { customer_id: number; customer_name: string | null; domains: string[] }[];
  listings: DiscoveryListing[];
  totals: {
    sites_auto: number;
    sites_review: number;
    pages_auto: number;
    pages_review: number;
    listings_auto: number;
    listings_review: number;
  };
};

export type SetupDispatch = {
  customer_id: number;
  site_key: string;
  queued: boolean;
  reason?: string | null;
  run_at?: string | null;
  status?: string | null;
};

export type ApplyResult = {
  sites_confirmed: number;
  sites_queued: number;
  sites_created: number;
  pages_linked: number;
  proposals_created: number;
  pages_queued: number;
  listings_linked: number;
  listings_queued: number;
  skipped: { item_id: string; reason: string }[];
  confirmed_pairs?: { customer_id: number; site_key: string }[];
  setup_dispatches?: SetupDispatch[];
  applied_at?: string;
  counts_unavailable?: boolean;
  preview_id?: string;
};

export type SiteDecisionResult = {
  id: number;
  status: string;
  site_created: boolean;
  setup?: SetupDispatch;
};

export type DiscoveryPlan = {
  preview_id: string;
  status: 'queued' | 'running' | 'done' | 'failed' | 'cancelled' | 'expired';
  progress: { done: number; total: number; phase?: 'own_site' | 'product_search' | 'pages' };
  applied: ApplyResult | null;
  result: DiscoveryResult | null;
  error?: string | null;
};

export type SiteCandidate = {
  id: number;
  customer_id: number;
  customer_name: string;
  domain: string;
  evidence: SiteEvidence;
  created_at: string | null;
  outcome?: string | null;
  reason?: string | null;
};

export type SiteCandidateQueue = {
  items: SiteCandidate[];
  no_longer_qualifies: SiteCandidate[];
};

export type SearchOptions = {
  min_interval_seconds: number;
  max_results: number;
  timeout_seconds: number;
  region?: string;
};

export type ListingScope = {
  enabled: boolean;
  recent_window_days: number;
  recent_interval_days: number;
  absent_days: number;
};

export type DiscoverySettingValues = {
  'listing_scope.settings': ListingScope;
  'tenant.country': { code: string; name: string };
  'tenant.domain_endings': string[];
  'discovery.search_providers': ProviderId[];
  'discovery.search_options': SearchOptions;
  'discovery.searxng_url': string;
  'discovery.excluded_domains': string[];
  'discovery.browser_fallback_enabled': boolean;
  'discovery.schedule_enabled': boolean;
  'discovery.scheduled_run_debounce_hours': number;
  'discovery.confirm_coalesce_seconds': number;
  'discovery.matrix_customer_ids': number[];
  'tenant.locale': string;
};
export type DiscoverySettingKey = keyof DiscoverySettingValues;
export type SettingWrite = {
  [K in DiscoverySettingKey]: { key: K; value: DiscoverySettingValues[K] };
}[DiscoverySettingKey];
export type TenantSettings = {
  settings: Partial<DiscoverySettingValues>;
  known_keys: string[];
};

export type CustomerPick = { id: number; customer_name: string; customer_code?: string };
export type ProductPick = { id: number; sku: string; name: string };

/** Full directory search (add non-reporting customers to a scope). */
export async function fetchCustomers(q: string, signal: AbortSignal): Promise<CustomerPick[]> {
  const page = await apiGet<{ items?: CustomerPick[] }>(customersListUrl(false, { q: q || undefined }), { signal });
  return page.items ?? [];
}

/** Reporting customers only (default scope). */
export async function fetchReportingCustomers(signal: AbortSignal): Promise<CustomerPick[]> {
  const page = await apiGet<{ items?: CustomerPick[] }>(customersListUrl(true), { signal });
  return page.items ?? [];
}

/** EntitySearchAutocomplete: reporting list when empty; full directory when query length ≥ 2. */
export async function fetchDiscoveryCustomerOptions(q: string, signal: AbortSignal): Promise<CustomerPick[]> {
  const trimmed = q.trim();
  if (trimmed.length >= 2) return fetchCustomers(trimmed, signal);
  return fetchReportingCustomers(signal);
}

export async function fetchProducts(q: string, signal: AbortSignal): Promise<ProductPick[]> {
  const page = await apiGet<{ items?: ProductPick[] }>(
    `/api/v1/products?page=1&page_size=25${q ? `&q=${encodeURIComponent(q)}` : ''}`,
    { signal },
  );
  return page.items ?? [];
}

export const customerLabel = (row: CustomerPick) => row.customer_name || 'Unnamed customer';
export const productLabel = (row: ProductPick) => `${row.sku} ${row.name}`.trim();

export function webUrl(value: string | null | undefined): boolean {
  return Boolean(value && /^https?:\/\//i.test(value));
}

/** Why a page or listing needs a person. Shared by the preview and the review queue. */
export const MATCH_REASONS: Record<string, string> = {
  code_proposed: 'The article code is not confirmed yet',
  code_expired: 'The article code is no longer valid',
  code_shared: 'The article code belongs to more than one product',
  code_conflict: 'The article codes on the page point to different products',
  barcode_conflict: 'The barcode on the page disagrees with the article code or model',
  model_conflict: 'The model on the page disagrees with the barcode or article code',
  other_page_confirmed: 'This product already has another confirmed page on this site',
};

const REASONS: Record<string, string> = {
  ...MATCH_REASONS,
  article_code: 'article code',
  no_likely_pages: 'No page on the site names these products',
  no_sitemap: 'The site has no readable page list',
  site_too_slow: 'The site answered too slowly',
  site_paused: 'The site asked for a pause',
  ambiguous_identity: 'More than one product matched',
  no_identity_on_page: 'No barcode or model was found on the page',
  page_unreadable: 'The page could not be read',
  identity_mismatch: 'The page matched a different product',
  time_limit: 'The time available for this check was reached',
  over_review_limit: 'Other candidates were placed ahead of this one for review',
  changed_since_preview: 'The saved records changed after this preview',
  already_in_review: 'Already in the review queue. Nothing new to save.',
  robots: 'The site does not allow this page to be checked',
  search_not_installed: 'Web search is not available on this server',
  settings_changed: 'Settings changed. Start a new preview before saving.',
  preview_expired: 'This preview expired. Start a new preview.',
  preview_not_done: 'This preview has not finished.',
};

export function discoveryReason(value: string | null | undefined): string {
  return value ? REASONS[value] ?? value.replaceAll('_', ' ') : '';
}

export function discoveryError(error: unknown): string {
  const message = safeDisplayError(error);
  try {
    const body = JSON.parse(message) as { code?: string; message?: string };
    return discoveryReason(body.code) || body.message || 'The request could not be completed.';
  } catch {
    return discoveryReason(message);
  }
}

const SETTINGS_MISSING_LABELS: Record<string, string> = {
  'tenant.country': 'Set the tenant country in Settings → Discovery.',
  'tenant.domain_endings': 'Set domain endings in Settings → Discovery.',
};

export type PreviewGateOpts = {
  busy?: boolean;
  capabilitiesLoading?: boolean;
  capabilitiesError?: boolean;
  customerPicked?: boolean;
  siteCustomerPicked?: boolean;
  domainFilled?: boolean;
  unlinkedCustomerPicked?: boolean;
  unlinkedSiteFilled?: boolean;
};

/** Human-readable reason a Discover/Preview control stays disabled, or null when it may run. */
export function previewBlockReason(
  capabilities: DiscoveryCapabilities | undefined,
  scope: PreviewRequest['scope'],
  opts: PreviewGateOpts = {},
): string | null {
  if (opts.busy) return null;
  if (opts.capabilitiesLoading) return 'Checking discovery availability…';
  if (opts.capabilitiesError) return 'Discovery availability could not be loaded.';
  if (!capabilities?.live_fetch) {
    return 'Live page checking is off on this server. Enable CIP_LISTING_LIVE_FETCH in apps/api/.env (or on the worker).';
  }
  const missing = capabilities.settings.missing;
  if (scope !== 'unlinked_listings' && missing.includes('tenant.country')) {
    return SETTINGS_MISSING_LABELS['tenant.country'];
  }
  if (
    (scope === 'customer' || scope === 'reporting') &&
    missing.includes('tenant.domain_endings')
  ) {
    return SETTINGS_MISSING_LABELS['tenant.domain_endings'];
  }
  if (scope === 'customer' && !opts.customerPicked) return 'Choose a customer to discover.';
  if (scope === 'domain') {
    if (!opts.siteCustomerPicked) return 'Choose the customer for this site.';
    if (!opts.domainFilled) return 'Enter a domain to discover.';
  }
  if (scope === 'unlinked_listings') {
    if (!opts.unlinkedCustomerPicked) return 'Choose the customer whose unlinked listings to match.';
    if (!opts.unlinkedSiteFilled) return 'Choose the site of those listings.';
  }
  return null;
}

export function previewAllowed(
  capabilities: DiscoveryCapabilities | undefined,
  scope: PreviewRequest['scope'],
  opts: PreviewGateOpts = {},
): boolean {
  if (opts.busy || opts.capabilitiesLoading || opts.capabilitiesError) return false;
  return previewBlockReason(capabilities, scope, opts) === null;
}

export type RunWait = {
  reason: 'worker_busy' | 'worker_not_running' | 'starting';
  label: string | null;
  since: string | null;
};

/** What a queued run is waiting for, in words. */
export function waitText(wait: RunWait | null | undefined): string {
  if (wait?.reason === 'worker_not_running') return 'Waiting: the background worker is not running';
  if (wait?.reason !== 'worker_busy') return 'Waiting to start';
  const since = wait.since ? new Date(wait.since) : null;
  const at = since && !Number.isNaN(since.getTime()) ? `, running since ${since.toLocaleTimeString()}` : '';
  return `Waiting for ${wait.label || 'other background work'} to finish${at}`;
}

export type UnlinkedSite = { site_key: string; display_name: string; unlinked: number };

export function useUnlinkedSites(customerId: number | null) {
  const keys = useDiscoveryKeys();
  return useQuery({
    queryKey: [...keys.root, 'unlinked-sites', customerId],
    queryFn: ({ signal }) =>
      apiGet<{ items: UnlinkedSite[] }>(`${ROOT}/unlinked-sites?customer_id=${customerId}`, { signal }),
    enabled: keys.ready && customerId != null,
    retry: false,
  });
}

export type MatchingRun = {
  customer_id: number;
  customer_name: string;
  site_key: string;
  status: 'queued' | 'running' | 'waiting' | 'done' | 'failed';
  stage: string | null;
  touched_at: string | null;
  finished_at: string | null;
  resume_at: string | null;
  pages_total: number | null;
  pages_done: number;
  counts: Record<string, number>;
  reason: string | null;
};

export function useMatchingRuns() {
  const keys = useDiscoveryKeys();
  return useQuery({
    queryKey: [...keys.root, 'matching'],
    queryFn: ({ signal }) => apiGet<{ items: MatchingRun[] }>(`${ROOT}/matching`, { signal }),
    enabled: keys.ready,
    retry: false,
    refetchInterval: 15000,
  });
}

export type DiscoveryRun = {
  waiting_for?: RunWait | null;
  preview_id: string;
  status: 'queued' | 'running' | 'done' | 'failed' | 'cancelled' | 'expired';
  progress: { done: number; total: number; phase?: 'own_site' | 'product_search' | 'pages' };
  created_at: string | null;
  finished_at: string | null;
  started_by: { id: string | null; name: string | null } | null;
  error: string | null;
  scope: string | null;
};

export function discoveryRunActive(status: string | null | undefined): boolean {
  return status === 'queued' || status === 'running';
}

/** The running server run wins over a preview id this tab remembered. */
export function visiblePreviewId(
  localId: string | null,
  run: { preview_id?: string | null; status?: string | null } | null,
  dismissedId: string | null,
): string | null {
  if (run && discoveryRunActive(run.status) && run.preview_id) return run.preview_id;
  if (localId) return localId;
  if (run?.preview_id && run.preview_id !== dismissedId) return run.preview_id;
  return null;
}

export function previewIdFromConflict(error: unknown): string | null {
  if (!error || typeof error !== 'object') return null;
  const id = (error as { previewId?: unknown }).previewId;
  return typeof id === 'string' && id ? id : null;
}

export function useDiscoveryCurrent() {
  const keys = useDiscoveryKeys();
  return useQuery({
    queryKey: [...keys.root, 'current'],
    queryFn: ({ signal }) => apiGet<{ run: DiscoveryRun | null }>(`${ROOT}/current`, { signal }),
    enabled: keys.ready,
    retry: false,
    refetchInterval: (query) => (discoveryRunActive(query.state.data?.run?.status) ? 2000 : 15000),
  });
}

function useDiscoveryKeys() {
  const me = useCurrentUser();
  const owner = [me.data?.tenant_id ?? '', me.data?.id ?? ''];
  return {
    ready: Boolean(me.data),
    root: ['listing-capture', 'discovery', ...owner] as const,
    settings: ['tenant-settings', ...owner] as const,
  };
}

export function useDiscoveryCapabilities() {
  const keys = useDiscoveryKeys();
  return useQuery({
    queryKey: [...keys.root, 'capabilities'],
    queryFn: ({ signal }) => apiGet<DiscoveryCapabilities>(`${ROOT}/capabilities`, { signal }),
    enabled: keys.ready,
    retry: false,
  });
}

export function useStartDiscoveryPreview() {
  const qc = useQueryClient();
  const keys = useDiscoveryKeys();
  return useMutation({
    mutationFn: (body: PreviewRequest) =>
      apiPost<{ preview_id: string; status: 'queued' }>(`${ROOT}/previews`, body),
    retry: false,
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: [...keys.root, 'current'] });
    },
    onError: () => {
      void qc.invalidateQueries({ queryKey: ['listing-capture', 'discovery'] });
    },
  });
}

export function useCancelDiscoveryPreview() {
  const qc = useQueryClient();
  const keys = useDiscoveryKeys();
  return useMutation({
    mutationFn: (previewId: string) =>
      apiPost<{ run: DiscoveryRun | null }>(`${ROOT}/previews/${encodeURIComponent(previewId)}/cancel`),
    retry: false,
    onSuccess: async () => {
      await qc.invalidateQueries({ queryKey: [...keys.root, 'current'] });
    },
  });
}

export function useDiscoveryPreview(previewId: string) {
  const keys = useDiscoveryKeys();
  return useQuery({
    queryKey: [...keys.root, 'preview', previewId],
    queryFn: ({ signal }) =>
      apiGet<DiscoveryPlan>(`${ROOT}/previews/${encodeURIComponent(previewId)}`, { signal }),
    enabled: keys.ready && Boolean(previewId),
    retry: false,
    refetchInterval: (query) =>
      query.state.data?.status === 'queued' || query.state.data?.status === 'running' ? 2000 : false,
  });
}

export function useApplyDiscoveryPreview(previewId: string) {
  const keys = useDiscoveryKeys();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => apiPost<ApplyResult>(`${ROOT}/previews/${encodeURIComponent(previewId)}/apply`),
    retry: false,
    onSuccess: async (applied) => {
      qc.setQueryData<DiscoveryPlan>([...keys.root, 'preview', previewId], (old) =>
        old ? { ...old, applied } : old,
      );
      await qc.invalidateQueries({ queryKey: ['listing-capture'] });
    },
  });
}

export function useSiteCandidates(status: 'proposed' | 'rejected' | 'confirmed' = 'proposed') {
  const keys = useDiscoveryKeys();
  return useQuery({
    queryKey: [...keys.root, 'site-candidates', status],
    queryFn: ({ signal }) =>
      apiGet<SiteCandidateQueue>(`${ROOT}/site-candidates?status=${status}`, { signal }),
    enabled: keys.ready,
    retry: false,
  });
}

export function useRejectOtherSeller() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ customer_id, domain }: { customer_id: number; domain: string }) =>
      apiPost<{ id: number; status: string }>(`${ROOT}/other-sellers/reject`, { customer_id, domain }),
    retry: false,
    onSuccess: async () => {
      await qc.invalidateQueries({ queryKey: ['listing-capture'] });
    },
  });
}

export function useRetryPairSetup() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ customer_id, site_key }: { customer_id: number; site_key: string }) =>
      apiPost<{ queued?: boolean; reason?: string | null; customer_id: number; site_key: string }>(
        '/api/v1/listing-capture/sites/setup',
        { customer_id, site_key },
      ),
    retry: false,
    onSuccess: async () => {
      await qc.invalidateQueries({ queryKey: ['listing-capture'] });
    },
  });
}

export function useDecideSiteCandidate() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, action }: { id: number; action: 'confirm' | 'reject' }) =>
      apiPost<SiteDecisionResult>(
        `${ROOT}/site-candidates/${id}`,
        { action },
      ),
    retry: false,
    onSuccess: async () => {
      await qc.invalidateQueries({ queryKey: ['listing-capture'] });
    },
  });
}

export function useDiscoverySettings() {
  const keys = useDiscoveryKeys();
  return useQuery({
    queryKey: keys.settings,
    queryFn: ({ signal }) => apiGet<TenantSettings>('/api/v1/tenant-settings', { signal }),
    enabled: keys.ready,
    retry: false,
  });
}

export function useSaveDiscoverySetting() {
  const keys = useDiscoveryKeys();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ key, value }: SettingWrite) =>
      apiPut<{ key: DiscoverySettingKey; value: DiscoverySettingValues[DiscoverySettingKey] }>(
        `/api/v1/tenant-settings/${encodeURIComponent(key)}`,
        { value },
      ),
    retry: false,
    onSuccess: async ({ key, value }) => {
      qc.setQueryData<TenantSettings>(keys.settings, (old) => ({
        known_keys: old?.known_keys ?? [],
        settings: { ...old?.settings, [key]: value },
      }));
      await qc.invalidateQueries({ queryKey: ['listing-capture', 'discovery'] });
    },
  });
}
