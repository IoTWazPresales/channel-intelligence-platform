'use client';

import {
  Accordion, AccordionDetails, AccordionSummary, Box, Button, Link, Stack, Table, TableBody,
  TableCell, TableHead, TableRow, Typography,
} from '@mui/material';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import NextLink from 'next/link';
import { Fragment, useMemo, useState } from 'react';

import { apiGet, apiPost, safeDisplayError } from '@/lib/api';
import { useCurrentUser } from '@/features/shell/useCurrentUser';
import { Panel } from '@/features/workbench-ui/Panel';
import { StatusChip } from '@/features/workbench-ui/controls';

import {
  fetchReportingCustomers,
  useDiscoveryCurrent,
  useDiscoveryPreview,
  useSiteCandidates,
} from './discoveryApi';
import { ListingLinksLens } from './ListingLinksLens';
import { SiteCandidatesQueue } from './SiteCandidatesQueue';

type SiteHealth = {
  site_key: string;
  configured: boolean;
  listings_due?: number;
  setup_reason?: string | null;
  next_action?: string | null;
};

type PairSetup = {
  customer_id: number;
  site_key: string;
  configured?: boolean;
  listings_due?: number;
  proposed_listings?: number;
  setup_reason?: string | null;
  next_action?: string | null;
  finished_at?: string | null;
  continuation_status?: string | null;
  poll_status?: string | null;
  pending_activation_count?: number;
  dead_listing_count?: number;
};

type DiscoveryRow = {
  customer_id: number;
  site_key: string | null;
};

type CaptureHealth = {
  sites?: SiteHealth[];
  exclusions?: DiscoveryRow[];
  configured?: DiscoveryRow[];
  pair_setup?: PairSetup[];
  pair_setup_unavailable?: boolean;
  continuation_unavailable?: boolean;
  data_unavailable?: boolean;
};

type LinkQueue = {
  items?: {
    customer_id?: number | null;
    listing_id?: number | null;
    listing_url?: string | null;
    reason?: string | null;
    site_key?: string | null;
  }[];
};

function pairPending(pair?: PairSetup): boolean {
  return pair?.continuation_status === 'queued'
    || pair?.continuation_status === 'running'
    || pair?.poll_status === 'queued'
    || pair?.poll_status === 'running';
}

function pairFailedState(pair?: PairSetup): boolean {
  return pair?.continuation_status === 'enqueue_failed'
    || pair?.continuation_status === 'interrupted'
    || pair?.poll_status === 'failed'
    || pair?.poll_status === 'partial'
    || pair?.poll_status === 'blocked'
    || pair?.poll_status === 'lost'
    || pair?.poll_status === 'read_failed'
    || pair?.poll_status === 'skipped'
    || ((pair?.pending_activation_count ?? 0) > 0 && !pairPending(pair));
}

function siteHref(domain: string): string {
  return `https://${domain.replace(/^https?:\/\//, '')}`;
}

/** The names the latest finished preview searched for this customer. */
function NamesSearched({ customerId }: { customerId: number }) {
  const current = useDiscoveryCurrent();
  const previewId = current.data?.run?.status === 'done' ? current.data.run.preview_id : '';
  const preview = useDiscoveryPreview(previewId);
  const names = preview.data?.result?.customers
    .find((row) => row.customer_id === customerId)?.names_searched;
  let text = 'Run discovery for this customer to see which names are searched.';
  if (current.isPending || (previewId && preview.isPending)) text = 'Loading the names searched…';
  else if (current.isError || preview.isError) text = 'The names searched could not be loaded.';
  else if (names?.length) text = `Names searched in the latest preview: ${names.join(' · ')}`;
  else if (names) text = 'No names were searched in the latest preview.';
  return (
    <Typography variant="body2" color="text.secondary" sx={{ overflowWrap: 'anywhere' }}
      data-testid={`discover-customer-names-${customerId}`}>
      {text}
    </Typography>
  );
}

export function DiscoverCustomerBoard() {
  const me = useCurrentUser();
  const canEdit = me.data?.role === 'admin' || me.data?.role === 'steward';
  const queryClient = useQueryClient();
  const [openId, setOpenId] = useState<number | null>(null);
  const [setupWatchUntil, setSetupWatchUntil] = useState<number | null>(null);
  const customers = useQuery({
    queryKey: ['listing-capture', 'reporting-customers'],
    queryFn: ({ signal }) => fetchReportingCustomers(signal),
  });
  const setup = useMutation({
    mutationFn: ({ customer_id, site_key }: { customer_id: number; site_key: string }) =>
      apiPost<{ queued: boolean; run_at?: string | null }>('/api/v1/listing-capture/sites/setup', {
        customer_id,
        site_key,
      }),
    onSuccess: async () => {
      setSetupWatchUntil(Date.now() + 10 * 60 * 1000);
      await queryClient.invalidateQueries({ queryKey: ['listing-capture', 'capture-health'] });
    },
  });
  const health = useQuery({
    queryKey: ['listing-capture', 'capture-health'],
    queryFn: ({ signal }) => apiGet<CaptureHealth>('/api/v1/listing-capture/capture-health', { signal }),
    refetchInterval: (query) => {
      if (setupWatchUntil != null && Date.now() < setupWatchUntil) return 4000;
      const pending = (query.state.data?.pair_setup ?? []).some(
        (pair) => pair.continuation_status === 'queued'
          || pair.continuation_status === 'running'
          || pair.poll_status === 'queued'
          || pair.poll_status === 'running',
      );
      return pending ? 4000 : false;
    },
  });
  const proposed = useSiteCandidates('proposed');
  const confirmed = useSiteCandidates('confirmed');
  const links = useQuery({
    queryKey: ['listing-capture', 'link-queue'],
    queryFn: ({ signal }) => apiGet<LinkQueue>('/api/v1/listing-capture/link-queue', { signal }),
  });
  const sitesByCustomer = useMemo(() => {
    const map = new Map<number, string[]>();
    const add = (customerId: number, siteKey: string | null | undefined) => {
      if (!siteKey) return;
      const current = map.get(customerId) ?? [];
      if (!current.includes(siteKey)) current.push(siteKey);
      map.set(customerId, current);
    };
    for (const row of [...(health.data?.configured ?? []), ...(health.data?.exclusions ?? [])]) {
      add(row.customer_id, row.site_key);
    }
    for (const pair of health.data?.pair_setup ?? []) add(pair.customer_id, pair.site_key);
    return map;
  }, [health.data]);
  const healthBySite = useMemo(() => {
    const map = new Map<string, SiteHealth>();
    for (const site of health.data?.sites ?? []) map.set(site.site_key, site);
    return map;
  }, [health.data]);
  const pairByCustomerSite = useMemo(() => {
    const map = new Map<string, PairSetup>();
    for (const pair of health.data?.pair_setup ?? []) {
      map.set(`${pair.customer_id}:${pair.site_key}`, pair);
    }
    return map;
  }, [health.data]);
  const domainByCustomer = useMemo(() => {
    const map = new Map<number, string>();
    for (const row of confirmed.data?.items ?? []) {
      if (!map.has(row.customer_id)) map.set(row.customer_id, row.domain);
    }
    return map;
  }, [confirmed.data]);

  const rows = customers.data ?? [];

  return (
    <Panel title="Customers" subtitle="One row per reporting customer. Open a row for the site, the review items, and the next action.">
      <Stack spacing={1} data-testid="discover-customer-board">
        {customers.isPending ? <Typography variant="body2">Loading customers…</Typography> : null}
        {customers.isError ? <Typography variant="body2">Customers could not be loaded.</Typography> : null}
        {customers.isSuccess && rows.length === 0 ? (
          <Typography variant="body2">No reporting customers.</Typography>
        ) : null}
        {rows.length > 0 ? (
          <Table size="small" aria-label="Reporting customers">
            <TableHead>
              <TableRow>
                <TableCell>Customer</TableCell>
                <TableCell>Own site</TableCell>
                <TableCell>Site status</TableCell>
                <TableCell align="right">Review</TableCell>
                <TableCell>Next action</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {rows.map((customer) => {
                const healthFailed = health.isError || health.data?.data_unavailable === true
                  || health.data?.continuation_unavailable === true;
                const customerSites = sitesByCustomer.get(customer.id) ?? [];
                const siteKey = customerSites[0] ?? null;
                const domain = domainByCustomer.get(customer.id) ?? null;
                const site = siteKey ? healthBySite.get(siteKey) : undefined;
                const customerPairs = customerSites
                  .map((key) => pairByCustomerSite.get(`${customer.id}:${key}`))
                  .filter((row): row is PairSetup => Boolean(row));
                const failedPair = customerPairs.find((row) =>
                  row.continuation_status === 'enqueue_failed'
                  || row.continuation_status === 'interrupted'
                  || row.poll_status === 'failed'
                  || row.poll_status === 'partial'
                  || row.poll_status === 'blocked'
                  || row.poll_status === 'lost'
                  || row.poll_status === 'read_failed'
                  || row.poll_status === 'skipped'
                  || ((row.pending_activation_count ?? 0) > 0 && !['queued', 'running'].includes(row.continuation_status ?? '')
                    && !['queued', 'running'].includes(row.poll_status ?? '')),
                );
                const pendingPair = customerPairs.find((row) =>
                  row.continuation_status === 'queued'
                  || row.continuation_status === 'running'
                  || row.poll_status === 'queued'
                  || row.poll_status === 'running',
                );
                const reviewPairs = customerPairs.filter((row) => Number(row.proposed_listings ?? 0) > 0);
                const reviewPair = reviewPairs[0];
                const pair = failedPair ?? pendingPair ?? reviewPair ?? (siteKey ? pairByCustomerSite.get(`${customer.id}:${siteKey}`) : undefined);
                const actionSiteKey = pair?.site_key ?? siteKey;
                const configured = Boolean(pair?.configured ?? site?.configured);
                const pendingLinks = Number(pair?.proposed_listings ?? 0);
                const continuation = pair?.continuation_status ?? null;
                const pollStatus = pair?.poll_status ?? null;
                const setupPending = continuation === 'queued' || continuation === 'running'
                  || pollStatus === 'queued' || pollStatus === 'running';
                const setupFailed = continuation === 'enqueue_failed' || continuation === 'interrupted'
                  || pollStatus === 'failed' || pollStatus === 'partial' || pollStatus === 'blocked'
                  || pollStatus === 'lost' || pollStatus === 'read_failed' || pollStatus === 'skipped'
                  || ((pair?.pending_activation_count ?? 0) > 0 && !setupPending);
                const needsConfirm = pendingLinks > 0 && !setupPending && !setupFailed;
                const reason = setupPending || setupFailed
                  ? (pair?.setup_reason || (setupPending ? 'Reader setup is queued' : 'Reader setup could not be queued'))
                  : needsConfirm
                  ? (pair?.setup_reason || 'Product pages found. Confirm the links to start reading prices.')
                  : configured
                    ? 'Configured'
                    : health.data?.pair_setup_unavailable
                      ? 'Setup reasons could not be loaded'
                      : (pair?.setup_reason || 'Reader setup has not run yet');
                const nextAction = setupPending || setupFailed
                  ? (pair?.next_action || (setupPending ? 'Wait for reader setup to finish.' : 'Set up the reader.'))
                  : needsConfirm
                  ? (pair?.next_action || 'Confirm the product-page links to start reading prices.')
                  : configured
                    ? 'None'
                    : health.data?.pair_setup_unavailable
                      ? 'Refresh this page. If it stays, set up the reader again.'
                      : (pair?.next_action || 'Set up the reader.');
                const customerLinks = (links.data?.items ?? []).filter((item) => item.customer_id === customer.id);
                const replacement = customerLinks.find((item) => item.reason === 'changed_destination');
                const replacementSite = replacement?.site_key
                  ?? customerSites.find((key) => customerLinks.some((item) =>
                    item.reason === 'changed_destination' && item.site_key === key,
                  ))
                  ?? actionSiteKey;
                const missingSite = customerPairs.find((row) => Number(row.dead_listing_count ?? 0) > 0)?.site_key
                  ?? (Number(pair?.dead_listing_count ?? 0) > 0 ? actionSiteKey : null);
                const missingPage = Boolean(missingSite);
                const reviewMove = Boolean(replacement) || missingPage;
                const review = (proposed.data?.items ?? []).filter((item) => item.customer_id === customer.id).length
                  + customerLinks.length;
                const status = healthFailed
                  ? 'Setup reasons could not be loaded'
                  : !siteKey
                    ? 'No site yet'
                    : replacement
                      ? 'A product page moved'
                    : missingPage
                      ? 'A product page is missing'
                    : setupPending || setupFailed
                      ? reason
                      : needsConfirm
                      ? reason
                      : configured
                        ? 'Configured'
                        : reason;
                const next = healthFailed
                  ? 'Refresh this page. If it stays, set up the reader again.'
                  : replacement
                    ? `Review replacement page for listing ${replacement.listing_id ?? ''}${replacementSite ? ` on ${replacementSite}` : ''}`.trim()
                  : missingPage
                    ? 'Search more product pages to find the replacement.'
                  : setupPending || setupFailed
                    ? nextAction
                    : needsConfirm
                    ? nextAction
                    : review > 0
                      ? `Review ${review}`
                      : !siteKey
                        ? 'Confirm a site'
                        : configured
                          ? 'None'
                          : nextAction;
                const pairButtons = customerSites.filter((key) => {
                  const row = pairByCustomerSite.get(`${customer.id}:${key}`);
                  return canEdit && !healthFailed && !pairPending(row);
                });
                const open = openId === customer.id;
                return (
                  <Fragment key={customer.id}>
                    <TableRow
                      hover
                      data-testid={`discover-customer-${customer.id}`}
                      onClick={() => setOpenId(open ? null : customer.id)}
                      sx={{ cursor: 'pointer' }}
                    >
                      <TableCell>
                        <Link
                          component={NextLink}
                          href={`/admin/customers?q=${encodeURIComponent(customer.customer_name)}`}
                          onClick={(event) => event.stopPropagation()}
                        >
                          {customer.customer_name}
                        </Link>
                      </TableCell>
                      <TableCell>
                        {domain ? (
                          <Link href={siteHref(domain)} target="_blank" rel="noopener noreferrer" onClick={(event) => event.stopPropagation()}>
                            {domain}
                          </Link>
                        ) : (siteKey || '—')}
                      </TableCell>
                      <TableCell>
                        <StatusChip
                          label={configured ? 'Configured' : 'Not configured'}
                          tone={configured ? 'success' : 'warning'}
                        />
                        <Typography variant="caption" display="block" data-testid={`discover-customer-status-${customer.id}`}>
                          {status}
                        </Typography>
                      </TableCell>
                      <TableCell align="right">{review}</TableCell>
                      <TableCell data-testid={`discover-customer-next-${customer.id}`}>
                        <Stack spacing={0.5} alignItems="flex-start">
                          <Typography variant="body2">{next}</Typography>
                          {pairButtons.map((key) => {
                            const row = pairByCustomerSite.get(`${customer.id}:${key}`);
                            const siteConfigured = Boolean(row?.configured ?? healthBySite.get(key)?.configured);
                            const pending = pairPending(row);
                            const failed = pairFailedState(row);
                            const busy = setup.isPending
                              && setup.variables?.customer_id === customer.id
                              && setup.variables?.site_key === key;
                            const siteMove = customerLinks.some((item) =>
                              item.reason === 'changed_destination' && (!item.site_key || item.site_key === key),
                            ) || Number(row?.dead_listing_count ?? 0) > 0;
                            const primary = key === actionSiteKey;
                            return (
                              <Button
                                key={key}
                                size="small"
                                data-testid={primary ? `discover-customer-setup-${customer.id}` : `discover-customer-setup-${customer.id}-${key}`}
                                disabled={busy || pending}
                                onClick={(event) => {
                                  event.stopPropagation();
                                  setup.mutate({ customer_id: customer.id, site_key: key });
                                }}
                              >
                                {busy
                                  ? 'Setting up…'
                                  : failed && !siteMove
                                    ? `Set up reader for ${key}`
                                    : siteConfigured
                                      ? (customerSites.length > 1 ? `Search more product pages for ${key}` : 'Search more product pages')
                                      : (customerSites.length > 1 ? `Set up reader for ${key}` : 'Set up reader')}
                              </Button>
                            );
                          })}
                          {failedPair && failedPair.site_key !== siteKey ? (
                            <Typography variant="caption" data-testid={`discover-customer-failed-site-${customer.id}`}>
                              {customer.customer_name} · {failedPair.site_key}: {failedPair.setup_reason || 'Reader setup could not be queued'}
                            </Typography>
                          ) : null}
                          {reviewPairs.map((review, index) => (
                            <Button
                              key={review.site_key}
                              size="small"
                              component={NextLink}
                              href={`/listing-capture?tab=proposals&proposal_customer=${customer.id}&proposal_site=${encodeURIComponent(review.site_key)}`}
                              data-testid={`discover-customer-confirm-${customer.id}${index ? `-${review.site_key}` : ''}`}
                              onClick={(event) => event.stopPropagation()}
                            >
                              Confirm product pages{customerSites.length > 1 ? ` for ${review.site_key}` : ''}
                            </Button>
                          ))}
                          {setup.isError
                            && setup.variables?.customer_id === customer.id
                            && setup.variables?.site_key === actionSiteKey ? (
                            <Typography variant="caption" color="error" data-testid={`discover-customer-setup-error-${customer.id}`}>
                              {safeDisplayError(setup.error) || 'Reader setup could not be started.'}
                            </Typography>
                          ) : null}
                        </Stack>
                      </TableCell>
                    </TableRow>
                    {open ? (
                      <TableRow data-testid={`discover-customer-detail-${customer.id}`}>
                        <TableCell colSpan={5}>
                          <Stack spacing={1.5}>
                            <Typography variant="body2">
                              {domain ? `Own site ${domain}. ` : 'No confirmed own site. '}
                              {status}
                              {siteKey && (!configured || needsConfirm) ? ` ${nextAction}` : ''}
                            </Typography>
                            <NamesSearched customerId={customer.id} />
                            <SiteCandidatesQueue customerId={customer.id} />
                            <ListingLinksLens customerId={customer.id} />
                          </Stack>
                        </TableCell>
                      </TableRow>
                    ) : null}
                  </Fragment>
                );
              })}
            </TableBody>
          </Table>
        ) : null}
      </Stack>
    </Panel>
  );
}

export function DiscoverDroppedRows() {
  const current = useDiscoveryCurrent();
  const previewId = current.data?.run?.status === 'done' ? current.data.run.preview_id : '';
  const preview = useDiscoveryPreview(previewId);
  const rows = (preview.data?.result?.customers ?? []).flatMap((customer) =>
    [...customer.candidates, ...(customer.other_retailers ?? [])]
      .filter((candidate) => candidate.outcome === 'dropped')
      .map((candidate) => ({
        customerName: customer.customer_name,
        domain: candidate.domain,
        reason: candidate.drop_reason || candidate.reason || 'Not usable',
      })),
  );
  return (
    <Accordion disableGutters data-testid="not-usable-rows">
      <AccordionSummary expandIcon={<Box component="span">⌄</Box>}>
        <Typography variant="subtitle2">
          {rows.length === 1 ? '1 not usable' : `${rows.length} not usable`}
        </Typography>
      </AccordionSummary>
      <AccordionDetails>
        {rows.length === 0 ? <Typography variant="body2">No unusable rows in the latest preview.</Typography> : null}
        {rows.map((row) => (
          <Typography key={`${row.customerName}:${row.domain}`} variant="body2">
            {row.customerName} · {row.domain} — {row.reason}
          </Typography>
        ))}
      </AccordionDetails>
    </Accordion>
  );
}
