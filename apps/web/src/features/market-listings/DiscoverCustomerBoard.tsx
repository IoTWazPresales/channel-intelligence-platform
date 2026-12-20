'use client';

import {
  Accordion, AccordionDetails, AccordionSummary, Box, Link, Stack, Table, TableBody,
  TableCell, TableHead, TableRow, Typography,
} from '@mui/material';
import { useQuery } from '@tanstack/react-query';
import NextLink from 'next/link';
import { Fragment, useMemo, useState } from 'react';

import { apiGet } from '@/lib/api';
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
  setup_reason?: string | null;
};

type DiscoveryRow = {
  customer_id: number;
  site_key: string | null;
};

type CaptureHealth = {
  sites?: SiteHealth[];
  exclusions?: DiscoveryRow[];
  configured?: DiscoveryRow[];
};

type LinkQueue = {
  items?: { customer_id?: number | null }[];
};

function siteHref(domain: string): string {
  return `https://${domain.replace(/^https?:\/\//, '')}`;
}

export function DiscoverCustomerBoard() {
  const customers = useQuery({
    queryKey: ['listing-capture', 'reporting-customers'],
    queryFn: ({ signal }) => fetchReportingCustomers(signal),
  });
  const health = useQuery({
    queryKey: ['listing-capture', 'capture-health'],
    queryFn: ({ signal }) => apiGet<CaptureHealth>('/api/v1/listing-capture/capture-health', { signal }),
  });
  const proposed = useSiteCandidates('proposed');
  const confirmed = useSiteCandidates('confirmed');
  const links = useQuery({
    queryKey: ['listing-capture', 'link-queue'],
    queryFn: ({ signal }) => apiGet<LinkQueue>('/api/v1/listing-capture/link-queue', { signal }),
  });
  const [openId, setOpenId] = useState<number | null>(null);

  const siteByCustomer = useMemo(() => {
    const map = new Map<number, string>();
    for (const row of [...(health.data?.configured ?? []), ...(health.data?.exclusions ?? [])]) {
      if (row.site_key && !map.has(row.customer_id)) map.set(row.customer_id, row.site_key);
    }
    return map;
  }, [health.data]);
  const healthBySite = useMemo(() => {
    const map = new Map<string, SiteHealth>();
    for (const site of health.data?.sites ?? []) map.set(site.site_key, site);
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
                const siteKey = siteByCustomer.get(customer.id) ?? null;
                const domain = domainByCustomer.get(customer.id) ?? null;
                const site = siteKey ? healthBySite.get(siteKey) : undefined;
                const review = (proposed.data?.items ?? []).filter((item) => item.customer_id === customer.id).length
                  + (links.data?.items ?? []).filter((item) => item.customer_id === customer.id).length;
                const status = !siteKey
                  ? 'No site yet'
                  : site?.configured
                    ? 'Configured'
                    : (site?.setup_reason || 'Reader setup has not run yet');
                const next = review > 0
                  ? `Review ${review}`
                  : !siteKey
                    ? 'Confirm a site'
                    : site?.configured
                      ? 'None'
                      : (site?.setup_reason || 'Reader setup has not run yet');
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
                          label={site?.configured ? 'Configured' : 'Not configured'}
                          tone={site?.configured ? 'success' : 'warning'}
                        />
                        <Typography variant="caption" display="block" data-testid={`discover-customer-status-${customer.id}`}>
                          {status}
                        </Typography>
                      </TableCell>
                      <TableCell align="right">{review}</TableCell>
                      <TableCell data-testid={`discover-customer-next-${customer.id}`}>{next}</TableCell>
                    </TableRow>
                    {open ? (
                      <TableRow data-testid={`discover-customer-detail-${customer.id}`}>
                        <TableCell colSpan={5}>
                          <Stack spacing={1.5}>
                            <Typography variant="body2">
                              {domain ? `Own site ${domain}. ` : 'No confirmed own site. '}
                              {status}
                            </Typography>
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
