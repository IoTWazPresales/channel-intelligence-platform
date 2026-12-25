'use client';

import type { ColDef, RowClickedEvent } from 'ag-grid-community';
import {
  Alert,
  Box,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  LinearProgress,
  Link,
  MenuItem,
  Snackbar,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableRow,
  TextField,
  Tooltip,
  Typography,
} from '@mui/material';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { usePathname, useRouter, useSearchParams } from 'next/navigation';
import { useCallback, useMemo, useRef, useState, type ChangeEvent } from 'react';

import { EnterpriseDataGrid } from '@/components/EnterpriseDataGrid';
import { ModuleDataSection } from '@/components/ModuleDataSection';
import { EntitySearchAutocomplete } from '@/features/commercial-planner/EntitySearchAutocomplete';
import { ActivationTimingAlerts } from '@/features/market-listings/ActivationTimingAlerts';
import { COMPETITION_CAPABILITIES, LISTING_CAPABILITIES } from '@/features/market-listings/capabilities';
import { DiscoverLinkLens, discoverSectionFromSearch } from '@/features/market-listings/DiscoverLinkLens';
import { useSiteCandidates, type SetupDispatch } from '@/features/market-listings/discoveryApi';
import { useStewardWriteAccess } from '@/features/shell/stewardAccess';
import { MarketChrome, marketLensFromLocation, type MarketLens } from '@/features/market-listings/MarketChrome';
import { CompetitionMatrixLens } from '@/features/market-listings/CompetitionMatrixLens';
import { CompetitionReviewQueue } from '@/features/market-listings/CompetitionReviewQueue';
import { PriceMatrixLens } from '@/features/market-listings/PriceMatrixLens';
import {
  formatElapsed,
  previewPhaseLabel,
  proposeFromPreview,
  type PreviewProgressUpdate,
} from '@/features/market-listings/proposeFromPreview';
import { SiteConfirmBar } from '@/features/market-listings/SiteConfirmBar';
import { customersListUrl } from '@/features/market-listings/listingCustomerScope';
import { type IntelligenceRow, useListingIntelligence } from '@/features/market-listings/listingIntelligence';
import { ListingOffersSupply } from '@/features/market-listings/ListingOffersSupply';
import { ListingQualityLens } from '@/features/market-listings/ListingQualityLens';
import { SubstrateOrPlanned } from '@/features/market-listings/SubstrateOrPlanned';
import { fmtMoney } from '@/features/promotions-funding/format';
import { apiGet, apiPost, apiPostFormData } from '@/lib/api';
import { CapabilityLedger } from '@/features/workbench-ui/CapabilityLedger';
import { TrendChart } from '@/features/workbench-ui/charts';
import { ScopeBar, StatusChip } from '@/features/workbench-ui/controls';
import { EntityContextPanel, KeyValueList } from '@/features/workbench-ui/EntityContextPanel';
import { FactColumnPicker, FactColumnsButton } from '@/features/workbench-ui/FactColumnPicker';
import { factGridLayout, useFactGridChrome } from '@/features/workbench-ui/gridFind';
import { useFactColumns } from '@/features/workbench-ui/useFactColumns';
import { HeadlineFigure, HeadlineStrip } from '@/features/workbench-ui/HeadlineFigure';
import { Panel, PanelRow } from '@/features/workbench-ui/Panel';

type Listing = {
  id: number;
  customer_id: number;
  /** Joined by the list API (N-0034); the page map below is the fallback. */
  customer_name?: string | null;
  customer_code?: string | null;
  product_id: number | null;
  product_sku?: string | null;
  product_name?: string | null;
  url: string;
  marketplace: string;
  status: string;
  source: string;
  external_id: string | null;
  /** Set by the API only when the stored URL is verified (see `listingUrlState`). */
  url_verified_at?: string | null;
  /** URL before a resolved product-page URL replaced it (meta_json.original_url). */
  original_url?: string | null;
};

/** Listings list: a page of rows plus real counts over every row (BACKLOG-226). */
type ListingsPayload = {
  items: Listing[];
  total?: number;
  /** Count per status over all rows (not the page). Absent on an older API. */
  status_counts?: Record<string, number>;
  unlinked?: number;
  data_unavailable?: boolean;
};

const LISTINGS_PAGE_SIZE = 200;
const LISTINGS_MAX_PAGES = 25;

type Proposal = {
  id: number;
  customer_id: number;
  marketplace: string;
  external_id: string;
  product_id: number | null;
  product_sku?: string | null;
  product_name?: string | null;
  status: string;
  suggested_url?: string | null;
  source?: string | null;
  editable?: boolean;
};

type RegistrationResult = { setup_dispatches?: SetupDispatch[] };

function reviewedProposal(proposal: Proposal) {
  return { id: proposal.id, product_id: proposal.product_id, external_id: proposal.external_id,
    suggested_url: proposal.suggested_url ?? null };
}

function activationMessage(dispatches: SetupDispatch[] | undefined, unlinked = false) {
  if (unlinked) return 'Listing saved. Link it to Product Master before monitoring.';
  if (dispatches?.some((row) => row.reason === 'enqueue_failed' || row.reason === 'dispatch_unknown')) {
    return 'Listing saved. Reader setup needs attention in Discover and Link.';
  }
  if (dispatches?.some((row) => row.queued || row.reason === 'already_queued' || row.reason === 'activation_pending')) {
    return 'Listing saved. Reader setup will continue automatically.';
  }
  return 'Listing saved. Check Discover and Link for monitoring status.';
}

type Observation = {
  id: number;
  listing_id: number;
  fetched_at: string | null;
  extracted_price: number | null;
  extracted_availability: string | null;
  cpor_activation_status: string | null;
  cpor_case_price: number | null;
};

type MapRow = {
  id: number;
  product_id?: number | null;
  internal_sku: string | null;
  product_name?: string | null;
  competitor_sku: string | null;
  competitor_name?: string | null;
  competitor_brand?: string | null;
  score: number;
  explanation: string;
  approval_status: string;
};

type PriceRow = {
  id: number;
  competitor_sku: string | null;
  observed_at: string;
  price: number;
  channel: string | null;
};

type CustomerList = { items?: { id: number; customer_code: string; customer_name: string }[] };

type CustomerPick = { id: number; customer_code: string; customer_name: string };

type ProductPick = { id: number; sku: string; name: string };

const ACTIVATION_LABEL: Record<string, string> = {
  not_activated: 'Not at promo price',
  price_consistent: 'Promo live at price',
  no_case_detected: 'No promotion covering today',
  no_listing: 'No product link',
  not_started: 'Window not started',
};

const LISTING_STATUS_LABEL: Record<string, string> = {
  active: 'Active',
  out_of_stock: 'Out of stock',
  delisted: 'Delisted',
  dead_link: 'Dead link',
};

const SOURCE_LABEL: Record<string, string> = {
  manual: 'Manual',
  csv: 'CSV',
  csv_import: 'CSV',
  feed_proposal: 'Feed proposal',
  auto_finder: 'Auto-finder',
  discovery: 'Automatic matching',
};

function fmtFetched(value: unknown): string {
  if (value == null || value === '') return '—';
  const raw = String(value);
  const d = new Date(raw);
  if (Number.isNaN(d.getTime())) return raw;
  return d.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
}

function approvalLabel(status: string): string {
  if (status === 'approved') return 'Approved';
  if (status === 'pending') return 'Pending';
  if (status === 'rejected') return 'Rejected';
  return status;
}

function approvalTone(status: string): 'success' | 'warning' | 'neutral' {
  if (status === 'approved') return 'success';
  if (status === 'pending') return 'warning';
  return 'neutral';
}

function listingTone(s: string): 'success' | 'warning' | 'danger' | 'neutral' {
  if (s === 'active') return 'success';
  if (s === 'out_of_stock') return 'warning';
  if (s === 'dead_link') return 'danger';
  return 'neutral';
}

function activationTone(a: string | null): 'success' | 'danger' | 'warning' | 'neutral' {
  if (a === 'price_consistent') return 'success';
  if (a === 'not_activated') return 'danger';
  if (a === 'no_listing') return 'warning';
  return 'neutral';
}

export type ListingUrlState = 'verified' | 'unverified' | 'dead';

/**
 * Whether a listing URL may be presented as a working link (N-0039).
 *
 * - `dead`: status is `dead_link` (the fetcher observed the link not resolving).
 * - `verified`: the API returned `url_verified_at`. The API sets it when
 *   `meta_json.url_verified_at` is stamped (a fetch of, or resolution to, this URL
 *   succeeded), or, when the site's reader fetches the stored URL itself, when an
 *   observation of this URL returned HTTP 200 with a successful parse. A reader that
 *   calls a data endpoint by page id does not verify the stored URL by a price alone.
 * - `unverified`: everything else.
 */
export function listingUrlState(l: Pick<Listing, 'status' | 'url_verified_at'>): ListingUrlState {
  if (l.status === 'dead_link') return 'dead';
  return l.url_verified_at ? 'verified' : 'unverified';
}

const HTTP_URL_RE = /^https?:\/\//i;

/** Listing URL: an anchor only when verified; otherwise plain text with a marker. */
export function ListingUrl({ listing }: { listing: Pick<Listing, 'url' | 'status' | 'url_verified_at'> }) {
  const state = listingUrlState(listing);
  if (state === 'verified' && HTTP_URL_RE.test(listing.url)) {
    return (
      <Tooltip describeChild title={`Verified ${fmtFetched(listing.url_verified_at)}`}>
        <Link
          href={listing.url}
          target="_blank"
          rel="noopener noreferrer"
          variant="body2"
          sx={{ wordBreak: 'break-all' }}
          data-testid="listing-url-link"
        >
          {listing.url}
        </Link>
      </Tooltip>
    );
  }
  return (
    <Stack spacing={0.5} alignItems="flex-start" data-testid="listing-url-text">
      <Typography variant="body2" component="span" sx={{ wordBreak: 'break-all' }}>
        {listing.url}
      </Typography>
      {state === 'dead' ? (
        <StatusChip label="Dead link" tone="danger" />
      ) : (
        <Tooltip describeChild title="Not yet confirmed to open the product page.">
          <span>
            <StatusChip label="Unverified link" tone="warning" />
          </span>
        </Tooltip>
      )}
    </Stack>
  );
}

type GridRow = Listing & {
  intel?: IntelligenceRow;
};

/** Optional `url` column keeps the ListingUrl rules (anchor only when verified, N-0039). */
function listingColDefFor(field: string): Partial<ColDef<GridRow>> {
  if (field !== 'url') return {};
  return {
    minWidth: 260,
    autoHeight: true,
    wrapText: true,
    valueFormatter: undefined,
    cellRenderer: (p: { data?: GridRow }) => (p.data ? <ListingUrl listing={p.data} /> : null),
  };
}

export function MarketSurface() {
  const steward = useStewardWriteAccess();
  const pathname = usePathname() || '/listing-capture';
  const search = useSearchParams();
  const router = useRouter();
  const qc = useQueryClient();
  const lens = marketLensFromLocation(pathname, search);
  const waitingSites = useSiteCandidates();
  const listingColumns = useFactColumns<GridRow>('listings', { colDefFor: listingColDefFor });
  const listingChrome = useFactGridChrome('listings', { layout: factGridLayout(listingColumns) });
  const customerFilter = search.get('customer');
  const proposalCustomer = search.get('proposal_customer');
  const proposalSite = search.get('proposal_site');
  const proposalScopeInvalid = (proposalCustomer !== null || proposalSite !== null) && (!proposalCustomer || !proposalSite?.trim());
  const productFilter = search.get('product');
  const activationFilter = search.get('activation');
  const worklistFilter = search.get('worklist') === '1';
  const listingParam = search.get('listing');
  const [selectedListing, setSelectedListing] = useState<number | null>(
    listingParam && /^\d+$/.test(listingParam) ? Number(listingParam) : null,
  );
  const [selectedMapping, setSelectedMapping] = useState<number | null>(null);
  const [addOpen, setAddOpen] = useState(false);
  const [customerId, setCustomerId] = useState('1');
  const [url, setUrl] = useState('');
  const [marketplace, setMarketplace] = useState('');
  const [productId, setProductId] = useState('');
  const [confirmUrl, setConfirmUrl] = useState('');
  const [confirmSeed, setConfirmSeed] = useState<Proposal | null>(null);
  const [bulkPair, setBulkPair] = useState('');
  const [bulkReviewed, setBulkReviewed] = useState<Proposal[]>([]);
  const [toast, setToast] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement | null>(null);

  const setParams = useCallback(
    (patch: Record<string, string | null>) => {
      const next = new URLSearchParams(search.toString());
      Object.entries(patch).forEach(([k, v]) => (v == null || v === '' ? next.delete(k) : next.set(k, v)));
      const qs = next.toString();
      router.replace(qs ? `${pathname}?${qs}` : pathname, { scroll: false });
    },
    [pathname, router, search],
  );

  const { data: listingsPage, isError: listingsIsError } = useQuery({
    queryKey: ['listing-capture', 'listings'],
    queryFn: async ({ signal }): Promise<ListingsPayload> => {
      // The API caps a page at 200 rows: read on until every row is here (total is real).
      let page = 1;
      let first: ListingsPayload | null = null;
      const items: Listing[] = [];
      while (page <= LISTINGS_MAX_PAGES) {
        const got = await apiGet<ListingsPayload>(
          `/api/v1/listing-capture/listings?page=${page}&page_size=${LISTINGS_PAGE_SIZE}`,
          { signal },
        );
        first ??= got;
        const rows = got.items ?? [];
        items.push(...rows);
        if (got.data_unavailable || rows.length < LISTINGS_PAGE_SIZE || items.length >= (got.total ?? 0)) break;
        page += 1;
      }
      return { ...(first as ListingsPayload), items };
    },
  });
  const intelQuery = useListingIntelligence();
  const intel = intelQuery.data;
  const { data: proposals } = useQuery({
    queryKey: ['listing-capture', 'proposals', proposalCustomer, proposalSite],
    queryFn: ({ signal }) =>
      apiGet<{ items: Proposal[] }>(`/api/v1/listing-capture/proposals?status=all${proposalCustomer && proposalSite ? `&customer_id=${encodeURIComponent(proposalCustomer)}&site_key=${encodeURIComponent(proposalSite)}` : ''}`, { signal }),
    enabled: !proposalScopeInvalid,
  });
  const suggestionGroups = useMemo(() => {
    const groups = new Map<string, Proposal[]>();
    for (const proposal of proposals?.items ?? []) {
      if (proposal.status !== 'proposed' || !proposal.suggested_url || proposal.product_id == null || proposal.editable === false) continue;
      const key = `${proposal.customer_id}:${proposal.marketplace}`;
      groups.set(key, [...(groups.get(key) ?? []), proposal]);
    }
    return groups;
  }, [proposals]);
  const { data: observations } = useQuery({
    queryKey: ['listing-capture', 'observations'],
    queryFn: ({ signal }) =>
      apiGet<{ items: Observation[]; data_unavailable?: boolean }>(
        '/api/v1/listing-capture/observations?limit=200',
        { signal },
      ),
  });
  const { data: listingMeta } = useQuery({
    queryKey: ['listing-capture', 'meta'],
    queryFn: ({ signal }) =>
      apiGet<{ sites?: { site_key: string; display_name: string; configured: boolean }[] }>(
        '/api/v1/listing-capture/meta',
        { signal },
      ),
    enabled: addOpen,
  });
  const siteChoices = listingMeta?.sites ?? [];
  const { data: customersPage } = useQuery({
    queryKey: ['customers', 'market-names'],
    queryFn: ({ signal }) => apiGet<CustomerList>(customersListUrl(true), { signal }),
    staleTime: 60_000,
  });
  const { data: customerHydrate } = useQuery({
    queryKey: ['customers', 'hydrate', customerFilter],
    queryFn: ({ signal }) =>
      apiGet<CustomerList>(`/api/v1/customers?page=1&page_size=1&customer_id=${customerFilter}`, { signal }),
    enabled: Boolean(customerFilter),
  });
  const { data: productHydrate } = useQuery({
    queryKey: ['products', 'hydrate', productFilter],
    queryFn: ({ signal }) =>
      apiGet<{ items?: ProductPick[] }>(
        `/api/v1/products?page=1&page_size=1&product_id=${productFilter}`,
        { signal },
      ),
    enabled: Boolean(productFilter),
  });
  const {
    data: mappings,
    isLoading: mappingsLoading,
    isError: mappingsIsError,
    error: mappingsError,
    refetch: refetchMappings,
  } = useQuery({
    queryKey: ['competition-mappings'],
    queryFn: ({ signal }) => apiGet<MapRow[]>('/api/v1/competition/mappings', { signal }),
  });
  const { data: prices } = useQuery({
    queryKey: ['competition-prices'],
    queryFn: ({ signal }) => apiGet<PriceRow[]>('/api/v1/competition/prices', { signal }),
    enabled: lens === 'competitor-prices' || lens === 'competition',
  });
  const mappingRows = Array.isArray(mappings) ? mappings : [];
  const priceRows = Array.isArray(prices) ? prices : [];

  const listings = listingsPage?.items ?? [];
  const intelById = useMemo(() => {
    const m = new Map<number, IntelligenceRow>();
    for (const row of intel?.items ?? []) m.set(row.listing_id, row);
    return m;
  }, [intel]);
  const lastCheckAt = useMemo(() => {
    let latest = '';
    for (const row of intelById.values()) {
      const stamp = row.last_fetched ?? '';
      if (stamp > latest) latest = stamp;
    }
    return latest || null;
  }, [intelById]);
  const customerName = useMemo(() => {
    const m = new Map<number, string>();
    for (const c of customersPage?.items ?? []) m.set(c.id, c.customer_name || c.customer_code);
    return m;
  }, [customersPage]);
  const customerPick = useMemo<CustomerPick | null>(() => {
    if (!customerFilter) return null;
    const id = Number(customerFilter);
    if (!Number.isFinite(id)) return null;
    return (
      customerHydrate?.items?.[0] ??
      customersPage?.items?.find((c) => c.id === id) ?? {
        id,
        customer_code: String(id),
        customer_name: '',
      }
    );
  }, [customerFilter, customerHydrate, customersPage]);
  const productPick = useMemo<ProductPick | null>(() => {
    if (!productFilter) return null;
    const id = Number(productFilter);
    if (!Number.isFinite(id)) return null;
    return (
      productHydrate?.items?.[0] ?? {
        id,
        sku: String(id),
        name: '',
      }
    );
  }, [productFilter, productHydrate]);

  const gridRows: GridRow[] = useMemo(
    () =>
      listings.map((l) => ({
        ...l,
        intel: intelById.get(l.id),
        customer_name: l.customer_name ?? customerName.get(l.customer_id),
      })),
    [listings, intelById, customerName],
  );

  const scoped = useMemo(() => {
    return gridRows.filter((l) => {
      if (customerFilter && String(l.customer_id) !== customerFilter) return false;
      if (productFilter && String(l.product_id ?? '') !== productFilter) return false;
      if (activationFilter && (l.intel?.activation_status ?? '') !== activationFilter) return false;
      return true;
    });
  }, [gridRows, customerFilter, productFilter, activationFilter]);

  /** Activation lens rows. When Brief deep-links with worklist=1, prefer the full
   * intelligence worklist (not the listings page_size=200) so the table matches the count. */
  const activationLensRows: GridRow[] = useMemo(() => {
    if (worklistFilter) {
      const byId = new Map(gridRows.map((l) => [l.id, l]));
      return (intel?.items ?? [])
        .filter((r) => Boolean(r.worklist))
        .filter((r) => !activationFilter || (r.activation_status ?? '') === activationFilter)
        .filter((r) => !customerFilter || String(r.customer_id) === customerFilter)
        .filter((r) => !productFilter || String(r.product_id ?? '') === productFilter)
        .map((r) => {
          const existing = byId.get(r.listing_id);
          if (existing) return existing;
          return {
            id: r.listing_id,
            customer_id: r.customer_id,
            customer_name: customerName.get(r.customer_id) ?? null,
            product_id: r.product_id,
            product_name: null,
            product_sku: null,
            url: r.url || '',
            marketplace: r.marketplace || '',
            status: 'active',
            source: 'intelligence',
            external_id: null,
            intel: r,
          };
        });
    }
    return gridRows
      .filter((l) => l.intel?.case_id)
      .filter((l) => !activationFilter || (l.intel?.activation_status ?? '') === activationFilter);
  }, [
    worklistFilter,
    intel,
    gridRows,
    activationFilter,
    customerFilter,
    productFilter,
    customerName,
  ]);

  /** Real counts come from the API over every matching row; the loaded rows are only a fallback. */
  const statusCounts = listingsPage?.status_counts;
  const listingsTotal = listingsPage?.total ?? listings.length;
  const listingsReady = listingsPage != null && !listingsPage.data_unavailable;
  const counts = {
    active: statusCounts ? (statusCounts.active ?? 0) : listings.filter((l) => l.status === 'active').length,
    problems: statusCounts
      ? (statusCounts.dead_link ?? 0) + (statusCounts.out_of_stock ?? 0)
      : listings.filter((l) => l.status === 'dead_link' || l.status === 'out_of_stock').length,
    unlinked: listingsPage?.unlinked ?? listings.filter((l) => !l.product_id).length,
    notActivated: (intel?.items ?? []).filter((r) => r.activation_status === 'not_activated').length,
    live: (intel?.items ?? []).filter((r) => r.activation_status === 'price_consistent').length,
    drifted: (intel?.items ?? []).filter(
      (r) => r.first_price != null && r.last_price != null && r.first_price !== r.last_price,
    ).length,
    proposals: (proposals?.items ?? []).filter((p) => p.status === 'proposed' || !p.status || p.status === 'pending')
      .length,
    pendingMappings: mappingRows.filter((m) => m.approval_status === 'pending').length,
    approvedMappings: mappingRows.filter((m) => m.approval_status === 'approved').length,
  };

  const selected =
    (selectedListing == null
      ? null
      : gridRows.find((l) => l.id === selectedListing) ??
        activationLensRows.find((l) => l.id === selectedListing) ??
        null);
  const selectedObs = useMemo(() => {
    const id = selected?.id;
    if (!id) return [];
    return (observations?.items ?? [])
      .filter((o) => o.listing_id === id)
      .slice()
      .reverse();
  }, [observations, selected]);

  const chartListing =
    selected ??
    gridRows.find((l) => (l.intel?.observation_count ?? 0) > 1) ??
    gridRows[0] ??
    null;
  const chartObs = useMemo(() => {
    const id = chartListing?.id;
    if (!id) return [];
    return (observations?.items ?? [])
      .filter((o) => o.listing_id === id && o.extracted_price != null)
      .slice()
      .reverse()
      .map((o) => ({
        date: (o.fetched_at || '').slice(0, 10),
        price: o.extracted_price,
        casePrice: o.cpor_case_price,
      }));
  }, [observations, chartListing]);

  const createMut = useMutation({
    mutationFn: () =>
      apiPost<RegistrationResult>('/api/v1/listing-capture/listings', {
        customer_id: Number(customerId),
        url: url.trim(),
        marketplace,
        product_id: productId.trim() ? Number(productId) : null,
      }),
    onSuccess: async (result) => {
      setAddOpen(false);
      setUrl('');
      setToast(activationMessage(result?.setup_dispatches, !productId.trim()));
      await qc.invalidateQueries({ queryKey: ['listing-capture'] });
    },
  });
  const importMut = useMutation({
    mutationFn: (file: File) => {
      const fd = new FormData();
      fd.append('file', file);
      return apiPostFormData<{ created: number; row_flags?: unknown[]; setup_dispatches?: SetupDispatch[] }>(
        '/api/v1/listing-capture/listings/import-csv',
        fd,
      );
    },
    onSuccess: (result) => {
      setToast(`${result.created} listings saved. ${result.row_flags?.length ?? 0} rows need review.${result.created > 0 ? ` ${activationMessage(result.setup_dispatches)}` : ''}`);
      return qc.invalidateQueries({ queryKey: ['listing-capture'] });
    },
  });
  const pollMut = useMutation({
    mutationFn: (listingIds?: number[]) =>
      apiPost('/api/v1/listing-capture/poll', listingIds ? { listing_ids: listingIds } : {}),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['listing-capture'] }),
  });
  const confirmMut = useMutation({
    mutationFn: () =>
      apiPost<RegistrationResult>(`/api/v1/listing-capture/proposals/${confirmSeed!.id}/confirm?customer_id=${confirmSeed!.customer_id}&site_key=${encodeURIComponent(confirmSeed!.marketplace)}`, {
        url: confirmUrl,
        reviewed: reviewedProposal(confirmSeed!),
      }),
    onSuccess: async (result) => {
      setToast(activationMessage(result?.setup_dispatches, confirmSeed?.product_id == null));
      setConfirmSeed(null);
      await qc.invalidateQueries({ queryKey: ['listing-capture'] });
    },
  });
  const rejectProposal = useMutation({
    mutationFn: (proposal: Proposal) => apiPost(`/api/v1/listing-capture/proposals/${proposal.id}/reject?customer_id=${proposal.customer_id}&site_key=${encodeURIComponent(proposal.marketplace)}`, {}),
    onSuccess: () => {
      setToast('Proposal rejected — the feed id is remembered so it is not re-proposed.');
      void qc.invalidateQueries({ queryKey: ['listing-capture'] });
    },
  });
  const confirmSuggested = useMutation({
    mutationFn: (reviewed: Proposal[]) => apiPost<RegistrationResult & { confirmed: number; skipped: unknown[]; proposed_remaining: number }>(
      `/api/v1/listing-capture/proposals/confirm-suggested?customer_id=${reviewed[0].customer_id}&site_key=${encodeURIComponent(reviewed[0].marketplace)}`,
      { reviewed: reviewed.map(reviewedProposal) },
    ),
    onSuccess: async (result) => {
      setBulkReviewed([]);
      setToast(`${result.confirmed} confirmed. ${result.proposed_remaining} proposals remain.${result.confirmed > 0 ? ` ${activationMessage(result.setup_dispatches)}` : ' Review the current proposals before retrying.'}`);
      await qc.invalidateQueries({ queryKey: ['listing-capture'] });
    },
  });
  const approve = useMutation({
    mutationFn: (id: number) => apiPost(`/api/v1/competition/mappings/${id}/approve`, {}),
    onSuccess: () => {
      setToast('Mapping approved — now reusable by the planner, dashboards and reports.');
      setSelectedMapping(null);
      void qc.invalidateQueries({ queryKey: ['competition-mappings'] });
    },
  });
  const rejectMap = useMutation({
    mutationFn: (id: number) => apiPost(`/api/v1/competition/mappings/${id}/reject`, {}),
    onSuccess: () => {
      setToast('Mapping rejected — kept for audit, hidden from consumers.');
      setSelectedMapping(null);
      void qc.invalidateQueries({ queryKey: ['competition-mappings'] });
    },
  });
  const [proposeProgress, setProposeProgress] = useState<PreviewProgressUpdate | null>(null);
  const [proposeOutcome, setProposeOutcome] = useState<string | null>(null);
  const proposeMaps = useMutation({
    mutationFn: () => {
      setProposeOutcome(null);
      setProposeProgress({
        status: 'queued',
        phase: 'queued',
        done: 0,
        total: 0,
        elapsedMs: 0,
      });
      return proposeFromPreview({
        post: apiPost,
        get: (path) => apiGet(path),
        wait: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
      }, { onProgress: setProposeProgress });
    },
    onSuccess: (res) => {
      const queued = res?.queued?.length ?? 0;
      const outcome = `Applied ${res?.auto ?? 0} match(es). ${queued} waiting for review. ${res?.prices ?? 0} price(s) stored.`;
      setProposeOutcome(outcome);
      setToast(outcome);
      void qc.invalidateQueries({ queryKey: ["competition-mappings"] });
      void qc.invalidateQueries({ queryKey: ["competition-prices"] });
    },
    onError: (err) => {
      const outcome = String((err as Error)?.message ?? "Propose failed");
      setProposeOutcome(outcome);
      setToast(outcome);
    },
  });
  const [priceImportText, setPriceImportText] = useState("[]");
  const importPrices = useMutation({
    mutationFn: async () => {
      let rows: unknown;
      try {
        rows = JSON.parse(priceImportText);
      } catch {
        throw new Error(
          "Price import JSON must be an array of {competitor_sku, price, observed_at?, channel?}",
        );
      }
      if (!Array.isArray(rows)) throw new Error("Price import JSON must be an array");
      return apiPost<{ created: number; skipped_unknown_skus: string[] }>(
        "/api/v1/competition/prices/import",
        { rows },
      );
    },
    onSuccess: (res) => {
      const skipped = res?.skipped_unknown_skus?.length ?? 0;
      setToast(
        `Imported ${res?.created ?? 0} price row(s)` +
          (skipped ? `; skipped ${skipped} unknown SKU(s)` : ""),
      );
      void qc.invalidateQueries({ queryKey: ['competition-prices'] });
    },
    onError: (err) => setToast(String((err as Error)?.message ?? "Price import failed")),
  });


  const listingCols = useMemo<ColDef<GridRow>[]>(
    () => [
      {
        field: 'customer_name',
        headerName: 'Customer',
        minWidth: 150,
        flex: 1,
        pinned: 'left',
        valueGetter: (p) => p.data?.customer_name ?? p.data?.customer_id,
      },
      {
        headerName: 'Product',
        minWidth: 220,
        flex: 1.5,
        valueGetter: (p) => p.data?.product_sku ?? p.data?.url,
        cellRenderer: (p: { data?: GridRow }) => (
          <Box sx={{ lineHeight: 1.2 }}>
            <Typography variant="body2" noWrap color={p.data?.product_id ? 'text.primary' : 'warning.main'}>
              {p.data?.product_name ??
                (p.data?.product_id ? `product ${p.data.product_id}` : 'No product link — resolve in Data & Stewardship')}
            </Typography>
            <Typography variant="caption" color="text.secondary" noWrap>
              {p.data?.product_sku ?? p.data?.url}
            </Typography>
          </Box>
        ),
      },
      {
        field: 'status',
        headerName: 'Listing',
        width: 130,
        cellRenderer: (p: { data?: GridRow }) =>
          p.data ? (
            <StatusChip label={LISTING_STATUS_LABEL[p.data.status] ?? p.data.status} tone={listingTone(p.data.status)} />
          ) : null,
      },
      {
        headerName: "Shopper's price",
        type: 'rightAligned',
        width: 115,
        valueGetter: (p) => p.data?.intel?.last_price ?? null,
        valueFormatter: (p) => (p.value == null ? '—' : fmtMoney(Number(p.value))),
      },
      {
        headerName: 'Buy box',
        width: 200,
        valueGetter: (p) => {
          const label = p.data?.intel?.buy_box_label;
          const seller = p.data?.intel?.buy_box_seller;
          if (!label) return '';
          return label === 'Competition' && seller ? `${label} · ${seller}` : label;
        },
      },
      {
        headerName: 'Δ since first',
        type: 'rightAligned',
        width: 115,
        valueGetter: (p) => {
          const a = p.data?.intel?.first_price;
          const b = p.data?.intel?.last_price;
          return a != null && b != null ? b - a : null;
        },
        valueFormatter: (p) =>
          p.value == null ? '—' : Number(p.value) === 0 ? '0' : `${Number(p.value) > 0 ? '+' : '−'}${fmtMoney(Math.abs(Number(p.value)))}`,
      },
      {
        headerName: 'Availability',
        width: 120,
        valueGetter: (p) => p.data?.intel?.last_availability,
        valueFormatter: (p) => (p.value ? String(p.value).replaceAll('_', ' ') : '—'),
      },
      {
        headerName: 'Badge',
        width: 110,
        valueGetter: (p) => p.data?.intel?.last_promo_badge ?? '',
      },
      {
        headerName: 'Promotion on shelf',
        width: 220,
        valueGetter: (p) => p.data?.intel?.activation_status,
        cellRenderer: (p: { data?: GridRow }) => {
          const a = p.data?.intel?.activation_status;
          return a ? <StatusChip label={ACTIVATION_LABEL[a] ?? a} tone={activationTone(a)} /> : '—';
        },
      },
      {
        headerName: 'Obs.',
        type: 'rightAligned',
        width: 80,
        valueGetter: (p) => p.data?.intel?.observation_count ?? 0,
      },
      {
        headerName: 'Span',
        type: 'rightAligned',
        width: 85,
        valueGetter: (p) => p.data?.intel?.span_days,
        valueFormatter: (p) => (p.value == null ? '—' : `${p.value} d`),
      },
      {
        field: 'source',
        headerName: 'Source',
        width: 130,
        valueFormatter: (p) => SOURCE_LABEL[String(p.value)] ?? String(p.value ?? ''),
      },
      {
        headerName: 'Fetched',
        width: 130,
        valueGetter: (p) => p.data?.intel?.last_fetched ?? null,
        valueFormatter: (p) => fmtFetched(p.value),
      },
      ...listingColumns.optionalColDefs,
    ],
    [listingColumns.optionalColDefs],
  );

  const mappingCols = useMemo<ColDef<MapRow>[]>(
    () => [
      {
        field: 'internal_sku',
        headerName: 'Our product',
        minWidth: 200,
        flex: 1.3,
        pinned: 'left',
        cellRenderer: (p: { data?: MapRow }) =>
          p.data ? (
            <Box sx={{ lineHeight: 1.2 }}>
              <Typography variant="body2" noWrap>
                {p.data.product_name ?? p.data.internal_sku ?? '—'}
              </Typography>
              <Typography variant="caption" color="text.secondary">
                {p.data.internal_sku}
              </Typography>
            </Box>
          ) : null,
      },
      {
        field: 'competitor_sku',
        headerName: 'Competing product',
        minWidth: 220,
        flex: 1.5,
        cellRenderer: (p: { data?: MapRow }) =>
          p.data ? (
            <Box sx={{ lineHeight: 1.2 }}>
              <Typography variant="body2" noWrap>
                {p.data.competitor_name ?? p.data.competitor_sku ?? '—'}
              </Typography>
              <Typography variant="caption" color="text.secondary">
                {[p.data.competitor_brand, p.data.competitor_sku].filter(Boolean).join(' · ')}
              </Typography>
            </Box>
          ) : null,
      },
      {
        field: 'score',
        headerName: 'Match score',
        width: 150,
        cellRenderer: (p: { data?: MapRow }) =>
          p.data ? (
            <Stack direction="row" spacing={1} alignItems="center" sx={{ width: '100%' }}>
              <LinearProgress
                variant="determinate"
                value={Math.max(0, Math.min(1, p.data.score)) * 100}
                sx={{ flex: 1, height: 6, borderRadius: 3 }}
                color={p.data.score >= 0.8 ? 'success' : p.data.score >= 0.6 ? 'primary' : 'warning'}
              />
              <Typography variant="caption" sx={{ fontVariantNumeric: 'tabular-nums', width: 36 }}>
                {Number(p.data.score).toFixed(3)}
              </Typography>
            </Stack>
          ) : null,
      },
      {
        field: 'approval_status',
        headerName: 'Approval',
        width: 120,
        cellRenderer: (p: { data?: MapRow }) =>
          p.data ? (
            <StatusChip
              label={approvalLabel(p.data.approval_status)}
              tone={approvalTone(p.data.approval_status)}
            />
          ) : null,
      },
      {
        headerName: 'Competitor prices',
        type: 'rightAligned',
        width: 150,
        valueGetter: (p) => {
          const sku = p.data?.competitor_sku;
          if (!sku) return 0;
          return priceRows.filter((row) => row.competitor_sku === sku).length;
        },
        valueFormatter: (p) => (p.value ? String(p.value) : 'none observed'),
      },
      {
        headerName: 'Competitor listing',
        width: 170,
        valueGetter: () => 'Not monitored (planned)',
      },
      { field: 'explanation', headerName: 'Why (stored)', flex: 1.4, minWidth: 240 },
    ],
    [prices],
  );

  const mapping = mappingRows.find((m) => m.id === selectedMapping) ?? null;
  /** Every listing's readings, from the fast endpoint (not only the rows loaded in the grid). */
  const obsCount = (intel?.items ?? []).reduce((n, r) => n + (r.observation_count ?? 0), 0);
  const listingsPart = listingsIsError || listingsPage?.data_unavailable
    ? 'Listings unavailable'
    : listingsPage
      ? `${listingsTotal} monitored listings`
      : 'Loading listings…';
  const observationsPart = intelQuery.failed
    ? 'Observations unavailable'
    : intelQuery.loading
      ? 'Loading observations…'
      : `${obsCount} observations`;
  const intelFigureState = intelQuery.loading ? 'loading' : intelQuery.failed ? 'empty' : 'ready';
  const intelFigureNote = intelQuery.failed ? 'Unavailable' : undefined;
  const listingFigureState = listingsReady ? 'ready' : listingsPage ? 'empty' : listingsIsError ? 'empty' : 'loading';
  const lastCheckText = intelQuery.failed
    ? 'unavailable'
    : intelQuery.loading
      ? 'loading…'
      : lastCheckAt
        ? fmtFetched(lastCheckAt)
        : 'not yet';

  const lensCounts: Partial<Record<MarketLens, number>> = {
    listings: listingsPage ? listingsTotal : undefined,
    proposals: counts.proposals,
    competition: counts.pendingMappings || undefined,
    activation: counts.notActivated || undefined,
    'discover-link': waitingSites.data?.items.length,
  };

  return (
    <Box data-testid="market-surface">
      <MarketChrome
        counts={lensCounts}
        meta={`${listingsPart} · ${observationsPart}`}
        actions={
          <>
            <Button variant="outlined" size="small" href="/reports">
              Open in Reports
            </Button>
            <Button variant="outlined" size="small" disabled={!steward.allowed} onClick={() => fileRef.current?.click()}>
              Import CSV
            </Button>
            <input
              ref={fileRef}
              type="file"
              accept=".csv"
              hidden
              onChange={(e) => {
                const f = e.target.files?.[0];
                e.target.value = '';
                if (f && steward.allowed) importMut.mutate(f);
              }}
            />
            <Button variant="contained" size="small" disabled={!steward.allowed} onClick={() => setAddOpen(true)} data-testid="market-add-listing">
              Add listing
            </Button>
          </>
        }
      >
        {lens === 'listings' || lens === 'history' ? (
          <Stack spacing={2} sx={{ mt: 2 }} data-testid="market-listings-lens">
            <Typography variant="body2" color="text.secondary" data-testid="listing-last-check">
              Last check:{' '}
              {lastCheckText}.
            </Typography>
            {intelQuery.failed ? (
              <Alert
                severity="warning"
                data-testid="listing-intelligence-error"
                action={
                  <Button color="inherit" size="small" onClick={() => void intelQuery.refetch()}>
                    Retry
                  </Button>
                }
              >
                The observation counts and promotion figures could not be loaded. Nothing here is zero
                because of this; try again.
              </Alert>
            ) : null}
            <HeadlineStrip columns={5}>
              <HeadlineFigure
                label="Active listings"
                value={counts.active}
                unit={`of ${listingsTotal}`}
                compact
                state={listingFigureState}
                stateNote={listingFigureState === 'empty' ? 'Unavailable' : undefined}
                caption={`${counts.problems} out of stock or dead`}
                severity={counts.problems ? 'warn' : 'good'}
              />
              <HeadlineFigure
                label="Promo live at price"
                value={counts.live}
                compact
                state={intelFigureState}
                stateNote={intelFigureNote}
                severity="good"
                caption="Observed price = case SRP in window"
                onClick={() => setParams({ activation: 'price_consistent' })}
              />
              <HeadlineFigure
                label="Promo not at price"
                value={counts.notActivated}
                compact
                state={intelFigureState}
                stateNote={intelFigureNote}
                severity={counts.notActivated ? 'bad' : 'neutral'}
                caption="Live case, shelf price differs"
                onClick={() => setParams({ activation: 'not_activated' })}
              />
              <HeadlineFigure
                label="Price moved since first seen"
                value={counts.drifted}
                compact
                state={intelFigureState}
                stateNote={intelFigureNote}
                caption="first ≠ last observation"
              />
              <HeadlineFigure
                label="Unlinked listings"
                value={counts.unlinked}
                compact
                state={listingFigureState}
                stateNote={listingFigureState === 'empty' ? 'Unavailable' : undefined}
                severity={counts.unlinked ? 'warn' : 'neutral'}
                caption="No product — resolve token"
              />
            </HeadlineStrip>
            {/* Monitored listings: the price matrix sits under the tiles and above the listings table
                (order 1) and the chart row (order 2). Price history keeps the page without it. */}
            {lens === 'listings' ? (
              <>
                <SiteConfirmBar />
                <PriceMatrixLens />
              </>
            ) : null}

            <Box
              sx={{
                order: 2,
                display: 'grid',
                gap: 2,
                gridTemplateColumns: { xs: 'minmax(0, 1fr)', lg: 'minmax(0, 3fr) minmax(300px, 2fr)' },
                alignItems: 'start',
              }}
            >
              <Panel
                title={
                  chartListing
                    ? `Observed price — ${chartListing.customer_name ?? chartListing.customer_id} · listing ${chartListing.id}`
                    : 'Observed price'
                }
                subtitle="Daily observations. Case SRP overlays when the observation carries a covering case. Observed only — no impact computed."
                actions={
                  chartListing ? (
                    <Button size="small" onClick={() => setSelectedListing(chartListing.id)}>
                      Open listing
                    </Button>
                  ) : undefined
                }
              >
                {chartObs.length >= 2 ? (
                  <TrendChart
                    data={chartObs}
                    x="date"
                    height={220}
                    yScale="fit"
                    unit="zar"
                    xAxisTitle="Date"
                    yAxisTitle="Price (R)"
                    series={[
                      { key: 'casePrice', label: 'Case SRP (window)', kind: 'area', tone: 'muted' },
                      { key: 'price', label: 'Observed price', kind: 'line', tone: 'primary' },
                    ]}
                  />
                ) : (
                  <Typography variant="body2" color="text.secondary">
                    Not enough priced observations yet to draw a history. Poll listings, then this chart fills from
                    stored observations — the observations grid is this same lens, not a separate operational page.
                  </Typography>
                )}
                <Box sx={{ mt: 2, borderTop: '1px solid', borderColor: 'divider', pt: 1.5 }}>
                  <Typography variant="subtitle2" sx={{ fontWeight: 600 }}>
                    Price moved since first seen
                  </Typography>
                  <Typography variant="caption" color="text.secondary">
                    first observation → latest, per listing. A stored comparison; no cause is inferred.
                  </Typography>
                  <Box sx={{ overflowX: 'auto', mt: 1 }}>
                    <Table size="small" sx={{ '& td, & th': { py: 0.5, whiteSpace: 'nowrap' } }}>
                      <TableHead>
                        <TableRow>
                          <TableCell>Listing</TableCell>
                          <TableCell align="right">First</TableCell>
                          <TableCell align="right">Latest</TableCell>
                          <TableCell align="right">Δ</TableCell>
                          <TableCell>Promotion covering</TableCell>
                        </TableRow>
                      </TableHead>
                      <TableBody>
                        {gridRows
                          .filter(
                            (l) =>
                              l.intel?.first_price != null &&
                              l.intel?.last_price != null &&
                              l.intel.first_price !== l.intel.last_price,
                          )
                          .map((l) => {
                            const d = (l.intel!.last_price ?? 0) - (l.intel!.first_price ?? 0);
                            return (
                              <TableRow
                                key={l.id}
                                hover
                                sx={{ cursor: 'pointer' }}
                                onClick={() => setSelectedListing(l.id)}
                              >
                                <TableCell>
                                  <Typography variant="body2">
                                    {l.customer_name ?? l.customer_id} · {l.id}
                                  </Typography>
                                  <Typography variant="caption" color="text.secondary">
                                    {l.intel?.observation_count ?? 0} obs · {l.intel?.span_days ?? 0} d
                                  </Typography>
                                </TableCell>
                                <TableCell align="right">{fmtMoney(l.intel!.first_price)}</TableCell>
                                <TableCell align="right">{fmtMoney(l.intel!.last_price)}</TableCell>
                                <TableCell
                                  align="right"
                                  sx={{ color: d < 0 ? 'success.main' : 'warning.main', fontWeight: 600 }}
                                >
                                  {d < 0 ? '−' : '+'}
                                  {fmtMoney(Math.abs(d))}
                                </TableCell>
                                <TableCell>
                                  {l.intel?.case_id
                                    ? `Case ${l.intel.case_id} · ${ACTIVATION_LABEL[l.intel.activation_status ?? ''] ?? l.intel.activation_status}`
                                    : 'none — a customer price move, not a promotion'}
                                </TableCell>
                              </TableRow>
                            );
                          })}
                      </TableBody>
                    </Table>
                  </Box>
                </Box>
              </Panel>
              <Stack spacing={2} sx={{ minWidth: 0 }}>
                <Panel title="Attention candidates" subtitle="Derived from stored observations; not yet a Brief signal (proposed)" flush>
                  <Stack spacing={0.25} sx={{ px: 1, pb: 1 }}>
                    {gridRows
                      .filter((l) => l.intel?.activation_status === 'not_activated')
                      .map((l) => (
                        <PanelRow
                          key={l.id}
                          severity="danger"
                          primary={`${l.customer_name ?? l.customer_id} · listing ${l.id} not at promo price`}
                          secondary={`observed ${fmtMoney(l.intel?.last_price)} vs case ${fmtMoney(l.intel?.case_price)}`}
                          onClick={() => setSelectedListing(l.id)}
                        />
                      ))}
                    {listings
                      .filter((l) => l.status === 'dead_link')
                      .map((l) => (
                        <PanelRow
                          key={l.id}
                          severity="warning"
                          primary={`${customerName.get(l.customer_id) ?? l.customer_id} · listing ${l.id} dead link`}
                          secondary="re-find or retire"
                          onClick={() => setSelectedListing(l.id)}
                        />
                      ))}
                    {listings
                      .filter((l) => !l.product_id)
                      .map((l) => (
                        <PanelRow
                          key={`u-${l.id}`}
                          severity="warning"
                          primary={`${customerName.get(l.customer_id) ?? l.customer_id} · listing without product`}
                          secondary={l.url}
                          figure="Resolve"
                          onClick={() => router.push('/admin/imports')}
                        />
                      ))}
                    <PanelRow
                      severity="info"
                      primary={`${counts.proposals} feed proposals waiting`}
                      secondary="Listing ids seen in sell-through feeds"
                      onClick={() => router.push('/listing-capture?tab=proposals')}
                    />
                  </Stack>
                </Panel>
                <CapabilityLedger items={LISTING_CAPABILITIES} />
              </Stack>
            </Box>

            <Box sx={{ order: 1 }}>
            <ScopeBar
              chips={[
                {
                  key: 'not_activated',
                  label: `Not at promo price · ${counts.notActivated}`,
                  active: activationFilter === 'not_activated',
                  onToggle: () =>
                    setParams({ activation: activationFilter === 'not_activated' ? null : 'not_activated' }),
                  tone: 'danger',
                },
                {
                  key: 'price_consistent',
                  label: `Promo live · ${counts.live}`,
                  active: activationFilter === 'price_consistent',
                  onToggle: () =>
                    setParams({
                      activation: activationFilter === 'price_consistent' ? null : 'price_consistent',
                    }),
                  tone: 'success',
                },
                {
                  key: 'no_case_detected',
                  label: 'No promotion covering',
                  active: activationFilter === 'no_case_detected',
                  onToggle: () =>
                    setParams({
                      activation: activationFilter === 'no_case_detected' ? null : 'no_case_detected',
                    }),
                },
              ]}
              summary={`${scoped.length} of ${listings.length} listings${customerFilter ? ' · customer scoped' : ''}${productFilter ? ' · product scoped' : ''}`}
              onClear={() => {
                setParams({ activation: null, customer: null, product: null });
                listingChrome.clearFind();
              }}
              clearAvailable={Boolean(activationFilter || customerFilter || productFilter || listingChrome.draft)}
              savedViews={listingChrome.viewNames}
              savedView={listingChrome.active}
              onSavedView={listingChrome.selectView}
              filters={
                <>
                {listingChrome.filters}
                <Stack direction="row" spacing={1} useFlexGap flexWrap="wrap" sx={{ minWidth: 280 }}>
                  <EntitySearchAutocomplete<CustomerPick>
                    label="Customer"
                    value={customerPick}
                    onChange={(v) => setParams({ customer: v ? String(v.id) : null })}
                    fetchOptions={async (q, signal) => {
                      const page = await apiGet<CustomerList>(
                        customersListUrl(false, { q: q || undefined }),
                        { signal },
                      );
                      return page.items ?? [];
                    }}
                    getOptionLabel={(o) => o.customer_name || o.customer_code}
                  />
                  <EntitySearchAutocomplete<ProductPick>
                    label="Product"
                    value={productPick}
                    onChange={(v) => setParams({ product: v ? String(v.id) : null })}
                    fetchOptions={async (q, signal) => {
                      const page = await apiGet<{ items?: ProductPick[] }>(
                        `/api/v1/products?page=1&page_size=25${q ? `&q=${encodeURIComponent(q)}` : ''}`,
                        { signal },
                      );
                      return page.items ?? [];
                    }}
                    getOptionLabel={(o) => `${o.sku} ${o.name}`.trim()}
                  />
                </Stack>
                </>
              }
              trailing={
                <Stack direction="row" spacing={1}>
                  {listingChrome.trailing}
                  <FactColumnsButton
                    gridId="listings"
                    onClick={listingColumns.openPicker}
                    count={listingColumns.optionalFields.length}
                  />
                  <Button size="small" variant="outlined" disabled={pollMut.isPending} onClick={() => pollMut.mutate(undefined)}>
                    Fetch now
                  </Button>
                </Stack>
              }
            />
            <FactColumnPicker {...listingColumns.pickerProps} />
            <ModuleDataSection
              isEmpty={scoped.length === 0}
              empty={{
                title: 'No listings in this scope',
                description: 'Clear the scope or add a listing for this customer / product.',
                primary: {
                  label: 'Clear scope',
                  onClick: () => setParams({ activation: null, customer: null, product: null }),
                },
              }}
            >
              <EnterpriseDataGrid<GridRow>
                ref={listingChrome.gridRef}
                quickFilterText={listingChrome.query}
                rowData={scoped}
                columnDefs={listingCols}
                height={380}
                gridOptions={{
                  onRowClicked: (e: RowClickedEvent<GridRow>) => e.data && setSelectedListing(e.data.id),
                  getRowId: (p) => String(p.data.id),
                }}
              />
            </ModuleDataSection>
            </Box>
          </Stack>
        ) : null}

        {lens === 'activation' ? (
          <Stack spacing={2} sx={{ mt: 2 }} data-testid="market-activation-lens">
            <Alert severity="info" variant="outlined">
              Each observation inside a live case window is compared with that case line’s SRP. Three outcomes only:{' '}
              <b>live at price</b>, <b>not at promo price</b>, <b>no promotion covering</b>. Late activation and early
              deactivation are read from the same checks, below.
            </Alert>
            <Box
              sx={{
                display: 'grid',
                gap: 2,
                gridTemplateColumns: { xs: 'minmax(0, 1fr)', md: 'minmax(0, 3fr) minmax(0, 2fr)' },
                alignItems: 'start',
              }}
            >
              <Panel title="Live cases on the shelf" subtitle="Same status the planner and the Case book show" flush>
                <Box sx={{ overflowX: 'auto' }}>
                  <Table size="small" sx={{ '& td, & th': { py: 0.7 } }}>
                    <TableHead>
                      <TableRow>
                        <TableCell>Case</TableCell>
                        <TableCell>Listing</TableCell>
                        <TableCell align="right">Case SRP</TableCell>
                        <TableCell align="right">Observed</TableCell>
                        <TableCell>Status</TableCell>
                      </TableRow>
                    </TableHead>
                    <TableBody>
                      {activationLensRows.map((l) => (
                          <TableRow
                            key={l.id}
                            hover
                            sx={{ cursor: 'pointer' }}
                            onClick={() => setSelectedListing(l.id)}
                          >
                            <TableCell>
                              <Typography variant="body2">Case {l.intel?.case_id}</Typography>
                            </TableCell>
                            <TableCell>
                              <Typography variant="body2">
                                {l.product_name ?? (l.product_id ? `product ${l.product_id}` : `listing ${l.id}`)}
                              </Typography>
                              <Typography variant="caption" color="text.secondary">
                                {l.customer_name ?? l.customer_id} · {l.intel?.last_promo_badge ? `badge “${l.intel.last_promo_badge}”` : 'no badge'}
                              </Typography>
                            </TableCell>
                            <TableCell align="right">{fmtMoney(l.intel?.case_price)}</TableCell>
                            <TableCell
                              align="right"
                              sx={{
                                fontWeight: 600,
                                color: l.intel?.activation_status === 'not_activated' ? 'error.main' : 'success.main',
                              }}
                            >
                              {fmtMoney(l.intel?.last_price)}
                            </TableCell>
                            <TableCell>
                              <StatusChip
                                label={ACTIVATION_LABEL[l.intel?.activation_status ?? ''] ?? l.intel?.activation_status ?? '—'}
                                tone={activationTone(l.intel?.activation_status ?? null)}
                              />
                            </TableCell>
                          </TableRow>
                        ))}
                    </TableBody>
                  </Table>
                </Box>
              </Panel>
              <Stack spacing={2}>
                <Panel title="Where this feeds" subtitle="The same listing evidence, four places" flush>
                  <Stack spacing={0.25} sx={{ px: 1, pb: 1 }}>
                    <PanelRow
                      severity="neutral"
                      primary="Promotion planner & Case book"
                      secondary="On-shelf column and the live-case decision list"
                      figure="Promotions & Funding"
                      onClick={() => router.push('/promotions')}
                    />
                    <PanelRow
                      severity="neutral"
                      primary="Attention (Brief)"
                      secondary="Signal promo_not_activated — listings on the worklist that are not at promo price"
                      figure="live"
                      onClick={() => router.push('/brief')}
                    />
                    <PanelRow
                      severity="neutral"
                      primary="Dashboards"
                      secondary="Activation rate by customer as a widget metric"
                      figure="Overview"
                      onClick={() => router.push('/brief')}
                    />
                    <PanelRow
                      severity="neutral"
                      primary="Claims"
                      secondary="A case whose listing never activated is a settlement risk — evidence, not a rule"
                      figure="Case book"
                      onClick={() => router.push('/commercial-planner/cpor-cases')}
                    />
                  </Stack>
                </Panel>
                <CapabilityLedger items={LISTING_CAPABILITIES.slice(2, 5)} title="Activation jobs" />
              </Stack>
            </Box>
            <ActivationTimingAlerts />
          </Stack>
        ) : null}

        {lens === 'proposals' ? (
          <Stack spacing={2} sx={{ mt: 2 }} data-testid="market-proposals-lens">
            <Alert severity="info" variant="outlined">
              Retailer sell-through feeds carry listing ids. CIP proposes them for the registry; a steward confirms.
              Same governance boundary as every other master-data proposal — nothing is auto-created.
            </Alert>
            {proposalScopeInvalid ? <Alert severity="warning" action={<Button onClick={() => setParams({ proposal_customer: null, proposal_site: null })}>All proposals</Button>}>Choose both a customer and site to review a specific pair.</Alert> : null}
            {proposalCustomer && proposalSite ? (
              <Stack direction="row" alignItems="center" spacing={1}>
                <Typography variant="body2">{customerName.get(Number(proposalCustomer)) ?? proposalCustomer} · {proposalSite}</Typography>
                <Button size="small" onClick={() => setParams({ proposal_customer: null, proposal_site: null })}>All proposals</Button>
              </Stack>
            ) : null}
            <Panel title="Proposed listings" subtitle={`${counts.proposals} waiting`} flush>
              {suggestionGroups.size > 0 ? (
                <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1} sx={{ p: 1.5 }}>
                  <TextField select label="Customer and site" size="small" value={bulkPair}
                    onChange={(event) => setBulkPair(event.target.value)} sx={{ minWidth: 260 }}>
                    <MenuItem value="">Select a pair</MenuItem>
                    {[...suggestionGroups].map(([key, group]) => (
                      <MenuItem key={key} value={key}>{customerName.get(group[0].customer_id) ?? group[0].customer_id} · {group[0].marketplace} ({group.length})</MenuItem>
                    ))}
                  </TextField>
                  <Button disabled={!steward.allowed || !suggestionGroups.has(bulkPair)} variant="outlined"
                    onClick={() => { confirmSuggested.reset(); setBulkReviewed((suggestionGroups.get(bulkPair) ?? []).slice(0, 500)); }}>
                    Review suggested links
                  </Button>
                </Stack>
              ) : null}
              <Box sx={{ overflowX: 'auto' }}>
                <Table size="small" sx={{ '& td, & th': { py: 0.7 } }}>
                  <TableHead>
                    <TableRow>
                      <TableCell>Customer</TableCell>
                      <TableCell>Feed id</TableCell>
                      <TableCell>Suggested URL</TableCell>
                      <TableCell>Product match</TableCell>
                      <TableCell>Source</TableCell>
                      <TableCell align="right">Decision</TableCell>
                    </TableRow>
                  </TableHead>
                  <TableBody>
                    {(proposals?.items ?? []).map((p) => {
                      const waiting = p.status === 'proposed' || !p.status || p.status === 'pending';
                      const matchLabel = [p.product_sku, p.product_name].filter(Boolean).join(' · ');
                      return (
                        <TableRow key={p.id} hover sx={{ opacity: waiting ? 1 : 0.55 }}>
                          <TableCell>{customerName.get(p.customer_id) ?? p.customer_id}</TableCell>
                          <TableCell sx={{ fontFamily: 'monospace', fontSize: 12 }}>{p.external_id}</TableCell>
                          <TableCell>
                            {p.suggested_url ?? (
                              <Typography variant="caption" color="warning.main">
                                none — paste a URL
                              </Typography>
                            )}
                          </TableCell>
                          <TableCell>
                            {matchLabel || p.product_id ? (
                              matchLabel || `product ${p.product_id}`
                            ) : (
                              <Typography variant="caption" color="warning.main">
                                unresolved token
                              </Typography>
                            )}
                          </TableCell>
                          <TableCell>
                            <Typography variant="caption" color="text.secondary">
                              {p.source?.trim() || `Sell-through feed (${p.marketplace})`}
                            </Typography>
                          </TableCell>
                          <TableCell align="right">
                            {waiting ? (
                              <Stack direction="row" spacing={0.5} justifyContent="flex-end">
                                <Button
                                  size="small"
                                  disabled={!steward.allowed || p.editable === false || rejectProposal.isPending}
                                  onClick={() => rejectProposal.mutate(p)}
                                >
                                  Reject
                                </Button>
                                <Button
                                  size="small"
                                  variant="contained"
                                  disabled={!steward.allowed || p.editable === false}
                                  onClick={() => {
                                    setConfirmSeed(p);
                                    setConfirmUrl(p.suggested_url?.trim() || '');
                                  }}
                                >
                                  Confirm
                                </Button>
                              </Stack>
                            ) : (
                              <StatusChip
                                label={p.status === 'confirmed' ? 'Added' : 'Rejected'}
                                tone={p.status === 'confirmed' ? 'success' : 'neutral'}
                              />
                            )}
                          </TableCell>
                        </TableRow>
                      );
                    })}
                  </TableBody>
                </Table>
              </Box>
            </Panel>
          </Stack>
        ) : null}

        {lens === 'competition-matrix' ? <CompetitionMatrixLens /> : null}

        {lens === 'competition' ? (
          <Stack spacing={2} sx={{ mt: 2 }} data-testid="market-competition-lens">
            <CompetitionReviewQueue />
            <HeadlineStrip columns={4}>
              <HeadlineFigure
                label="Approved mappings"
                value={counts.approvedMappings}
                compact
                caption="Stored match score"
              />
              <HeadlineFigure
                label="Pending review"
                value={counts.pendingMappings}
                compact
                severity={counts.pendingMappings ? 'warn' : 'neutral'}
                caption="Need a decision"
              />
              <HeadlineFigure
                label="Competitor prices observed"
                value={prices?.length ?? 0}
                compact
                caption="Observed prices only — nothing inferred"
              />
              <HeadlineFigure
                label="Competitor impact"
                value="—"
                compact
                caption="Not calculated, so it is not shown as a number"
              />
            </HeadlineStrip>
            <Box
              sx={{
                display: 'grid',
                gap: 2,
                gridTemplateColumns: { xs: 'minmax(0, 1fr)', lg: 'minmax(0, 3fr) minmax(300px, 2fr)' },
                alignItems: 'start',
              }}
            >
              <Stack spacing={2} sx={{ minWidth: 0 }}>
                <ScopeBar
                  chips={[
                    {
                      key: 'pending',
                      label: `Pending · ${counts.pendingMappings}`,
                      active: false,
                      onToggle: () => undefined,
                      tone: 'warning',
                    },
                    {
                      key: 'approved',
                      label: `Approved · ${counts.approvedMappings}`,
                      active: false,
                      onToggle: () => undefined,
                      tone: 'success',
                    },
                  ]}
                  summary={`${mappingRows.length} mappings · our SKU ↔ competitor SKU`}
                  trailing={
                    <Button
                      size="small"
                      variant="outlined"
                      disabled={proposeMaps.isPending}
                      onClick={() => proposeMaps.mutate()}
                    >
                      {proposeMaps.isPending ? "Scoring…" : "Propose candidates"}
                    </Button>
                  }
                />
                {proposeMaps.isPending || proposeProgress || proposeOutcome ? (
                  <Alert
                    severity={proposeMaps.isError ? 'error' : proposeMaps.isSuccess ? 'success' : 'info'}
                    data-testid="propose-progress"
                  >
                    {proposeMaps.isPending && proposeProgress ? (
                      <Stack spacing={0.5}>
                        <Typography variant="body2">{previewPhaseLabel(proposeProgress.phase)}</Typography>
                        <Typography variant="body2">
                          Checked {proposeProgress.done} of {proposeProgress.total}
                          {' · '}
                          {formatElapsed(proposeProgress.elapsedMs)}
                        </Typography>
                        <LinearProgress
                          variant={proposeProgress.total > 0 ? 'determinate' : 'indeterminate'}
                          value={proposeProgress.total > 0 ? Math.min(100, (proposeProgress.done / proposeProgress.total) * 100) : undefined}
                          aria-label="Propose candidates progress"
                        />
                      </Stack>
                    ) : (
                      <Typography variant="body2">{proposeOutcome}</Typography>
                    )}
                  </Alert>
                ) : null}
                <ModuleDataSection
                  isLoading={mappingsLoading}
                  isError={mappingsIsError}
                  error={
                    mappingsIsError
                      ? new Error(String((mappingsError as Error)?.message ?? 'Failed to load competitor mappings'))
                      : null
                  }
                  onRetry={() => void refetchMappings()}
                  isEmpty={mappingRows.length === 0}
                  empty={{
                    title: 'No competitor mappings yet',
                    description:
                      'A mapping pairs our SKU with a competitor SKU. Propose candidates reads the competitor pages, scores them, and stores the matches that clear the auto threshold, with their prices. Review rows stay on the queue until you confirm them. You can also add a match from Import Center.',
                    primary: { label: 'Import Center', href: '/admin/imports' },
                  }}
                  loadingLabel="Loading competitor mappings…"
                >
                  <EnterpriseDataGrid<MapRow>
                    rowData={mappingRows}
                    columnDefs={mappingCols}
                    height={380}
                    gridOptions={{
                      onRowClicked: (e: RowClickedEvent<MapRow>) => e.data && setSelectedMapping(e.data.id),
                      getRowId: (p) => String(p.data.id),
                    }}
                  />
                </ModuleDataSection>
              </Stack>
              <Stack spacing={2}>
                <Panel title="Where this feeds" subtitle="Approved mappings are reused elsewhere" flush>
                  <Stack spacing={0.25} sx={{ px: 1, pb: 1 }}>
                    <PanelRow
                      severity="neutral"
                      primary="Promotion planner"
                      secondary="Competitors column per line: mapped counts, not inferences"
                      figure="Promotions & Funding"
                      onClick={() => router.push('/promotions')}
                    />
                    <PanelRow
                      severity="neutral"
                      primary="Planning lineup"
                      secondary="Competing product visible beside each ranked SKU"
                      figure="Planning"
                      onClick={() => router.push('/lineup/cases')}
                    />
                    <PanelRow
                      severity="neutral"
                      primary="Stock & Sell-through"
                      secondary="Product context panel lists mapped competitors"
                      figure="Stock"
                      onClick={() => router.push('/stock')}
                    />
                  </Stack>
                </Panel>
                <CapabilityLedger items={COMPETITION_CAPABILITIES} />
              </Stack>
            </Box>
          </Stack>
        ) : null}

        {lens === 'competitor-prices' ? (
          <Stack spacing={2} sx={{ mt: 2 }}>
            <Panel
              title="Import competitor prices"
              subtitle="JSON array of observations against existing competitor SKUs"
              flush
            >
              <Stack spacing={1} sx={{ p: 1.5 }}>
                <Typography variant="body2" color="text.secondary">
                  Paste a JSON array of rows with competitor_sku, price (must be positive), and optional observed_at / channel.
                  Unknown SKUs are skipped; products are not created. Prices attach to competitor SKUs
                  whether or not a mapping is approved.
                </Typography>
                <Box
                  component="textarea"
                  aria-label="Competitor price import JSON"
                  value={priceImportText}
                  onChange={(e: ChangeEvent<HTMLTextAreaElement>) => setPriceImportText(e.target.value)}
                  rows={6}
                  sx={{
                    width: "100%",
                    fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace",
                    fontSize: 12,
                    p: 1,
                    borderRadius: 1,
                    border: "1px solid",
                    borderColor: "divider",
                    bgcolor: "background.paper",
                  }}
                />
                <Box>
                  <Button
                    size="small"
                    variant="contained"
                    disabled={importPrices.isPending}
                    onClick={() => importPrices.mutate()}
                  >
                    {importPrices.isPending ? "Importing…" : "Import prices"}
                  </Button>
                </Box>
              </Stack>
            </Panel>
            {priceRows.length > 0 ? (
              <EnterpriseDataGrid<PriceRow>
                rowData={priceRows}
                columnDefs={[
                  { field: "competitor_sku", headerName: "Comp SKU", pinned: "left" },
                  { field: "observed_at", headerName: "Observed" },
                  { field: "price", headerName: "Price", type: "numericColumn" },
                  { field: "channel", headerName: "Channel" },
                ]}
                height={380}
              />
            ) : (
              <Typography variant="body2" color="text.secondary">
                No competitor prices loaded yet. Import observations above against existing competitor SKUs.
                Mapping approval is separate; prices are observations, never inferred impact.
              </Typography>
            )}
          </Stack>
        ) : null}

        {lens === 'competitor-listings' ? (
          <SubstrateOrPlanned
            status="planned"
            title="Competitor listings — planned"
            body="Extend the listing registry so a competitor product can be monitored on the same retailer pages as ours (BACKLOG §9.9). The registry, fetcher and history already exist for our products; the delta is a product-dimension that allows competitor SKUs. Shown so you know where it will live; nothing here works yet."
            related={[{ label: 'Monitored listings', href: '/listing-capture?tab=registry' }]}
          />
        ) : null}

        {lens === 'quality' ? <ListingQualityLens /> : null}
        {lens === 'discover-link' ? <DiscoverLinkLens section={discoverSectionFromSearch(search)} /> : null}
      </MarketChrome>

      <EntityContextPanel
        open={!!selected}
        onClose={() => setSelectedListing(null)}
        kicker={selected ? `Listing ${selected.id} · ${LISTING_STATUS_LABEL[selected.status] ?? selected.status}` : undefined}
        title={selected ? `${selected.customer_name ?? selected.customer_id} · listing ${selected.id}` : ''}
        subtitle={selected?.url}
        width={520}
        figures={
          selected ? (
            <HeadlineStrip columns={3}>
              <HeadlineFigure
                label="Shopper's price"
                value={selected.intel?.last_price == null ? '—' : fmtMoney(selected.intel.last_price)}
                dense
              />
              <HeadlineFigure
                label="Since first seen"
                value={
                  selected.intel?.first_price != null && selected.intel?.last_price != null
                    ? selected.intel.last_price === selected.intel.first_price
                      ? '0'
                      : `${selected.intel.last_price > selected.intel.first_price ? '+' : '−'}${fmtMoney(Math.abs(selected.intel.last_price - selected.intel.first_price))}`
                    : '—'
                }
                dense
                caption={`${selected.intel?.observation_count ?? 0} obs · ${selected.intel?.span_days ?? 0} d`}
              />
              <HeadlineFigure
                label="Promotion"
                value={ACTIVATION_LABEL[selected.intel?.activation_status ?? ''] ?? selected.intel?.activation_status ?? 'none'}
                dense
                severity={
                  selected.intel?.activation_status === 'not_activated'
                    ? 'bad'
                    : selected.intel?.activation_status === 'price_consistent'
                      ? 'good'
                      : 'neutral'
                }
              />
            </HeadlineStrip>
          ) : null
        }
        related={
          selected
            ? [
                ...(selected.product_id
                  ? [
                      { label: 'Stock cover & sell-through', href: `/stock?product=${selected.product_id}`, hint: 'Stock & Sell-through' },
                      {
                        label: 'Competitor mappings for this SKU',
                        href: `/competition?tab=mappings`,
                        hint: 'Market › Competition',
                      },
                    ]
                  : [{ label: 'Resolve product token', href: '/admin/imports', hint: 'Data & Stewardship' }]),
              ]
            : []
        }
        footer={
          selected ? (
            <>
              <Button size="small" variant="outlined" disabled={pollMut.isPending} onClick={() => pollMut.mutate([selected.id])}>
                Fetch now
              </Button>
              <Button size="small" variant="outlined" onClick={() => setSelectedListing(null)}>
                Close
              </Button>
            </>
          ) : null
        }
      >
        {selected ? (
          <Stack spacing={2.5}>
            {selectedObs.filter((o) => o.extracted_price != null).length >= 2 ? (
              <TrendChart
                data={selectedObs
                  .filter((o) => o.extracted_price != null)
                  .map((o) => ({
                    date: (o.fetched_at || '').slice(0, 10),
                    price: o.extracted_price,
                    casePrice: o.cpor_case_price,
                  }))}
                x="date"
                height={160}
                yScale="fit"
                unit="zar"
                xAxisTitle="Date"
                yAxisTitle="Price (R)"
                series={[
                  { key: 'casePrice', label: 'Case SRP', kind: 'area', tone: 'muted' },
                  { key: 'price', label: 'Observed', kind: 'line', tone: 'primary' },
                ]}
              />
            ) : (
              <Typography variant="caption" color="text.secondary">
                Price history for this listing renders from its {selected.intel?.observation_count ?? 0} observations.
              </Typography>
            )}
            <ListingOffersSupply
              listingId={selected.id}
              customerId={selected.customer_id}
              productId={selected.product_id}
            />
            <KeyValueList
              items={[
                { k: 'URL', v: <ListingUrl listing={selected} /> },
                ...(selected.original_url
                  ? [
                      {
                        k: 'Original URL',
                        v: (
                          <Typography variant="body2" color="text.secondary" sx={{ wordBreak: 'break-all' }}>
                            {selected.original_url}
                          </Typography>
                        ),
                      },
                    ]
                  : []),
                { k: 'Marketplace', v: selected.marketplace },
                { k: 'Source', v: SOURCE_LABEL[selected.source] ?? selected.source },
                {
                  k: 'Observations',
                  v: `${selected.intel?.observation_count ?? 0} over ${selected.intel?.span_days ?? 0} days${(selected.intel?.span_days ?? 0) < 14 ? ' — below 14-day readiness' : ''}`,
                },
              ]}
            />
            {selected.intel?.activation_status === 'not_activated' ? (
              <Alert severity="error" variant="outlined">
                {selected.intel.activation_message ||
                  `Case SRP ${fmtMoney(selected.intel.case_price)} but the shelf shows ${fmtMoney(selected.intel.last_price)}. This is an observation.`}
              </Alert>
            ) : null}
          </Stack>
        ) : null}
      </EntityContextPanel>

      <EntityContextPanel
        open={!!mapping}
        onClose={() => setSelectedMapping(null)}
        kicker={mapping ? `Mapping ${mapping.id} · ${mapping.approval_status}` : undefined}
        title={mapping ? `${mapping.internal_sku ?? 'SKU'} ↔ ${mapping.competitor_sku ?? 'competitor'}` : ''}
        width={480}
        figures={
          mapping ? (
            <HeadlineStrip columns={2}>
              <HeadlineFigure
                label="Match score"
                value={Number(mapping.score).toFixed(3)}
                dense
                caption="Stored match score, not a blended estimate"
                severity={mapping.score >= 0.8 ? 'good' : mapping.score >= 0.6 ? 'neutral' : 'warn'}
              />
              <HeadlineFigure label="Approval" value={mapping.approval_status} dense />
            </HeadlineStrip>
          ) : null
        }
        footer={
          mapping && mapping.approval_status === 'pending' ? (
            <>
              <Button size="small" variant="outlined" color="error" onClick={() => rejectMap.mutate(mapping.id)}>
                Reject
              </Button>
              <Button
                size="small"
                variant="contained"
                onClick={() => approve.mutate(mapping.id)}
                data-testid="mapping-approve"
              >
                Approve mapping
              </Button>
            </>
          ) : mapping ? (
            <Button size="small" variant="outlined" onClick={() => setSelectedMapping(null)}>
              Close
            </Button>
          ) : null
        }
      >
        {mapping ? (
          <Stack spacing={2}>
            <Typography variant="body2">{mapping.explanation}</Typography>
            <Alert severity="info" variant="outlined">
              A mapping says “these compete”. Production stores one score and one explanation string — there is no
              factor panel (the lab 0.810 vs 0.781 split is a fixture artefact and is not shown).
            </Alert>
          </Stack>
        ) : null}
      </EntityContextPanel>

      <Dialog open={addOpen} onClose={() => setAddOpen(false)} fullWidth maxWidth="sm">
        <DialogTitle>Add listing</DialogTitle>
        <DialogContent>
          <Stack spacing={1.5} sx={{ pt: 1 }}>
            <TextField size="small" label="Customer id" value={customerId} onChange={(e) => setCustomerId(e.target.value)} />
            <TextField size="small" label="URL" value={url} onChange={(e) => setUrl(e.target.value)} fullWidth />
            <TextField
              select
              size="small"
              label="Site"
              value={marketplace}
              onChange={(e) => setMarketplace(e.target.value)}
              helperText={siteChoices.length ? 'Sites configured for this tenant' : 'Add a site under Sites & sellers'}
              data-testid="listing-add-site"
            >
              {siteChoices.map((site) => (
                <MenuItem key={site.site_key} value={site.site_key}>
                  {site.display_name}
                </MenuItem>
              ))}
            </TextField>
            <TextField
              size="small"
              label="Product id (optional)"
              value={productId}
              onChange={(e) => setProductId(e.target.value)}
            />
            {createMut.isError ? <Alert severity="error">{String((createMut.error as Error)?.message)}</Alert> : null}
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setAddOpen(false)}>Cancel</Button>
          <Button
            variant="contained"
            disabled={!steward.allowed || !url.trim() || !marketplace || createMut.isPending}
            onClick={() => createMut.mutate()}
          >
            Save
          </Button>
        </DialogActions>
      </Dialog>

      <Dialog open={!!confirmSeed} onClose={() => setConfirmSeed(null)} fullWidth maxWidth="sm">
        <DialogTitle>Confirm feed proposal</DialogTitle>
        <DialogContent>
          <Typography variant="body2" sx={{ mb: 1 }}>
            {confirmSeed?.marketplace} · {confirmSeed?.external_id}
          </Typography>
          <TextField size="small" label="Listing URL" value={confirmUrl} onChange={(e) => setConfirmUrl(e.target.value)} fullWidth />
          {confirmMut.isError ? <Alert severity="error">{String((confirmMut.error as Error)?.message)}</Alert> : null}
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setConfirmSeed(null)}>Cancel</Button>
          <Button
            variant="contained"
            disabled={!steward.allowed || confirmSeed?.editable === false || !confirmUrl.trim() || confirmMut.isPending}
            onClick={() => confirmMut.mutate()}
          >
            Confirm → create listing
          </Button>
        </DialogActions>
      </Dialog>

      <Dialog open={bulkReviewed.length > 0} onClose={() => setBulkReviewed([])} fullWidth maxWidth="md">
        <DialogTitle>Confirm {bulkReviewed.length} suggested links</DialogTitle>
        <DialogContent dividers>
          {bulkReviewed[0] ? <Typography variant="body2" sx={{ mb: 1 }}>{bulkReviewed[0].marketplace} · {customerName.get(bulkReviewed[0].customer_id) ?? bulkReviewed[0].customer_id}</Typography> : null}
          <Stack spacing={1}>
            {bulkReviewed.map((row) => <Box key={row.id}>
              <Typography variant="body2">{row.product_name ?? row.product_sku ?? row.external_id}</Typography>
              <Typography variant="caption" sx={{ overflowWrap: 'anywhere' }}>{row.suggested_url}</Typography>
            </Box>)}
          </Stack>
          {confirmSuggested.isError ? <Alert severity="error">{String((confirmSuggested.error as Error)?.message)}</Alert> : null}
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setBulkReviewed([])}>Cancel</Button>
          <Button variant="contained" disabled={!steward.allowed || confirmSuggested.isPending || bulkReviewed.length === 0}
            onClick={() => confirmSuggested.mutate(bulkReviewed)}>Confirm suggested links</Button>
        </DialogActions>
      </Dialog>

      <Snackbar
        open={!!toast}
        autoHideDuration={4000}
        onClose={() => setToast(null)}
        message={toast}
        anchorOrigin={{ vertical: 'bottom', horizontal: 'center' }}
      />
    </Box>
  );
}
