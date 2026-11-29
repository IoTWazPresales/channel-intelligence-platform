'use client';

import { Box, Button, Stack, Typography } from '@mui/material';
import { useEffect, useState } from 'react';

import { Panel } from '@/features/workbench-ui/Panel';

import { useCurrentUser } from '@/features/shell/useCurrentUser';

import { DiscoveryLens } from './DiscoveryLens';
import {
  discoveryError,
  type SiteEvidence,
  useDiscoveryCurrent,
  useDiscoveryPreview,
  useRejectOtherSeller,
  useSiteCandidates,
} from './discoveryApi';
import { ListingCoverageLens } from './ListingCoverageLens';
import { ReaderHealthTable } from './ListingCaptureHealth';
import { ListingLinksLens } from './ListingLinksLens';
import { ListingSitesLens } from './ListingSitesLens';
import { DiscoveryEvidence, SiteCandidatesQueue } from './SiteCandidatesQueue';

export type DiscoverSection = 'discovery' | 'sites' | 'links' | 'coverage';

/** Old market tabs still name a section of this one lens. */
export function discoverSectionFromSearch(search: URLSearchParams): DiscoverSection {
  const tab = (search.get('tab') || '').toLowerCase();
  if (tab === 'sites' || tab === 'links' || tab === 'coverage') return tab;
  return 'discovery';
}

function OtherSellers() {
  const me = useCurrentUser();
  const canEdit = me.data?.role === 'admin' || me.data?.role === 'steward';
  const current = useDiscoveryCurrent();
  const previewId = current.data?.run?.status === 'done' ? current.data.run.preview_id : '';
  const preview = useDiscoveryPreview(previewId);
  const reject = useRejectOtherSeller();
  const remembered = useSiteCandidates('rejected');
  const [rejected, setRejected] = useState<Set<string>>(() => new Set());
  const rememberedKeys = new Set(
    (remembered.data?.items ?? []).map((item) => `${item.customer_id}:${item.domain}`),
  );
  const rows = (preview.data?.result?.customers ?? []).flatMap((customer) =>
    customer.candidates
      .filter((candidate) => candidate.outcome === 'other_seller')
      .map((candidate) => ({
        customerId: customer.customer_id,
        customerName: customer.customer_name,
        domain: candidate.domain,
        reason: candidate.reason || candidate.drop_reason || 'Found only by a product search',
        evidence: candidate.evidence,
      })),
  );
  return (
    <Panel title="Other sellers found" subtitle="Read only. Reject keeps the domain off this customer's queue.">
      <Stack spacing={1} data-testid="other-sellers">
        {current.isPending || (previewId && preview.isPending) ? (
          <Typography variant="body2">Loading other sellers…</Typography>
        ) : null}
        {preview.isError ? <Typography variant="body2">{discoveryError(preview.error)}</Typography> : null}
        {reject.isError ? <Typography variant="body2">{discoveryError(reject.error)}</Typography> : null}
        {!preview.isPending && rows.length === 0 ? (
          <Typography variant="body2">No other sellers in the latest preview.</Typography>
        ) : null}
        {rows.map((row) => {
          const key = `${row.customerId}:${row.domain}`;
          const done = rejected.has(key) || rememberedKeys.has(key);
          return (
            <Stack key={key} direction={{ xs: 'column', sm: 'row' }} spacing={1}
              alignItems={{ sm: 'center' }} justifyContent="space-between" data-testid={`other-seller-${row.domain}`}>
              <Box sx={{ minWidth: 0 }}>
                <Typography variant="body2" sx={{ overflowWrap: 'anywhere' }}>
                  {row.customerName} · {row.domain}
                </Typography>
                <Typography variant="caption" color="text.secondary">{done ? 'Rejected' : row.reason}</Typography>
                <DiscoveryEvidence evidence={row.evidence as SiteEvidence} />
              </Box>
              {done ? null : canEdit ? (
                <Button size="small" variant="outlined" disabled={reject.isPending}
                  onClick={() => reject.mutate(
                    { customer_id: row.customerId, domain: row.domain },
                    { onSuccess: () => setRejected((current) => new Set(current).add(key)) },
                  )}>
                  Reject
                </Button>
              ) : null}
            </Stack>
          );
        })}
      </Stack>
    </Panel>
  );
}

export function DiscoverLinkLens({ section }: { section: DiscoverSection }) {
  useEffect(() => {
    const hash = window.location.hash.replace('#', '');
    const node = document.getElementById(hash || `discover-section-${section}`);
    if (node && typeof node.scrollIntoView === 'function') node.scrollIntoView({ block: 'start' });
  }, [section]);

  return (
    <Stack spacing={3} data-testid="discover-link-lens">
      <Box id="discover-section-discovery" data-testid="discover-section-run">
        <Typography variant="h6">Run discovery</Typography>
        <DiscoveryLens includeQueue={false} />
      </Box>
      <Box id="discover-section-queue" data-testid="discover-section-queue">
        <SiteCandidatesQueue />
      </Box>
      <Box id="discover-section-links" data-testid="discover-section-links">
        <Typography variant="h6">Product pages waiting</Typography>
        <ListingLinksLens />
      </Box>
      <Box id="discover-section-other" data-testid="discover-section-other">
        <OtherSellers />
      </Box>
      <Box id="discover-section-sites" data-testid="discover-section-sites">
        <Typography variant="h6">Sites & sellers</Typography>
        <ListingSitesLens />
        <ReaderHealthTable />
      </Box>
      <Box id="discover-section-coverage" data-testid="discover-section-coverage">
        <Typography variant="h6">Coverage</Typography>
        <ListingCoverageLens />
      </Box>
    </Stack>
  );
}
