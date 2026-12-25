'use client';

import {
  Accordion, AccordionDetails, AccordionSummary, Box, Button, Stack, Typography,
} from '@mui/material';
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
import { MatchingRuns } from './MatchingRuns';
import { DiscoverCustomerBoard, DiscoverDroppedRows } from './DiscoverCustomerBoard';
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
    (customer.other_retailers ?? []).map((candidate) => ({
      customerId: customer.customer_id,
      customerName: customer.customer_name,
      domain: candidate.domain,
      outcome: candidate.outcome,
      reason: candidate.reason || candidate.drop_reason || 'Found only by a product search',
      evidence: candidate.evidence,
    })),
  );
  return (
    <Panel title="Other retailers selling these products"
      subtitle="Found by product searches. Not the customer's own site, and never saved as one.">
      <Accordion disableGutters data-testid="other-retailers">
        <AccordionSummary expandIcon={<Box component="span">⌄</Box>}>
          <Typography variant="subtitle2">
            {rows.length === 1 ? '1 retailer' : `${rows.length} retailers`} in the latest preview
          </Typography>
        </AccordionSummary>
        <AccordionDetails>
          <Stack spacing={1} data-testid="other-sellers">
            {current.isPending || (previewId && preview.isPending) ? (
              <Typography variant="body2">Loading other retailers…</Typography>
            ) : null}
            {preview.isError ? <Typography variant="body2">{discoveryError(preview.error)}</Typography> : null}
            {reject.isError ? <Typography variant="body2">{discoveryError(reject.error)}</Typography> : null}
            {!preview.isPending && rows.length === 0 ? (
              <Typography variant="body2">No other retailers in the latest preview.</Typography>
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
                  {done || row.outcome !== 'other_seller' ? null : canEdit ? (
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
        </AccordionDetails>
      </Accordion>
    </Panel>
  );
}

/** Put an old tab, or a hash in that lens, at the top of the page scroller. */
export function alignDiscoverSection(section: DiscoverSection): boolean {
  const hash = window.location.hash.replace(/^#/, '');
  const node = document.getElementById(hash || `discover-section-${section}`);
  const scroller = node?.closest('main');
  if (!node || !(scroller instanceof HTMLElement)) return false;
  const delta = node.getBoundingClientRect().top - scroller.getBoundingClientRect().top;
  if (Math.abs(delta) >= 1) scroller.scrollTop += delta;
  return true;
}

export function DiscoverLinkLens({ section }: { section: DiscoverSection }) {
  useEffect(() => {
    const root = document.querySelector('[data-testid="discover-link-lens"]');
    const align = () => alignDiscoverSection(section);
    align();
    const scroller = root?.closest('main');
    let observer: ResizeObserver | null = null;
    const stop = () => observer?.disconnect();
    if (root instanceof Element && typeof ResizeObserver !== 'undefined') {
      observer = new ResizeObserver(() => align());
      observer.observe(root);
    }
    const timer = window.setTimeout(stop, 12000);
    const onKey = (event: KeyboardEvent) => {
      if (['ArrowDown', 'ArrowUp', 'PageDown', 'PageUp', 'Home', 'End', ' '].includes(event.key)) stop();
    };
    const onPointerDown = (event: PointerEvent) => {
      if (!(scroller instanceof HTMLElement)) return;
      const rect = scroller.getBoundingClientRect();
      const onScrollbar = event.clientX >= rect.left + scroller.clientWidth
        || event.clientY >= rect.top + scroller.clientHeight;
      if (onScrollbar) stop();
    };
    scroller?.addEventListener('wheel', stop, { passive: true });
    scroller?.addEventListener('touchmove', stop, { passive: true });
    scroller?.addEventListener('pointerdown', onPointerDown);
    window.addEventListener('keydown', onKey);
    return () => {
      window.clearTimeout(timer);
      scroller?.removeEventListener('wheel', stop);
      scroller?.removeEventListener('touchmove', stop);
      scroller?.removeEventListener('pointerdown', onPointerDown);
      window.removeEventListener('keydown', onKey);
      stop();
    };
  }, [section]);

  return (
    <Stack spacing={2} data-testid="discover-link-lens">
      <Box id="discover-section-discovery" data-testid="discover-section-run">
        <Typography variant="h6">Run discovery</Typography>
        <DiscoveryLens includeQueue={false} />
      </Box>
      <Box id="discover-section-customers" data-testid="discover-section-customers">
        <DiscoverCustomerBoard />
      </Box>
      <Box id="discover-section-queue" data-testid="discover-section-queue">
        <Accordion disableGutters>
          <AccordionSummary expandIcon={<Box component="span">⌄</Box>}>
            <Typography variant="subtitle2">Sites waiting for review</Typography>
          </AccordionSummary>
          <AccordionDetails>
            <SiteCandidatesQueue />
          </AccordionDetails>
        </Accordion>
      </Box>
      <Box id="discover-section-links" data-testid="discover-section-links">
        <MatchingRuns />
        <Accordion disableGutters defaultExpanded={section === 'links'}>
          <AccordionSummary expandIcon={<Box component="span">⌄</Box>}>
            <Typography variant="subtitle2">Product pages waiting</Typography>
          </AccordionSummary>
          <AccordionDetails>
            <ListingLinksLens />
          </AccordionDetails>
        </Accordion>
      </Box>
      <Box id="discover-section-other" data-testid="discover-section-other">
        <DiscoverDroppedRows />
        <OtherSellers />
      </Box>
      <Box id="discover-section-sites" data-testid="discover-section-sites">
        <Accordion disableGutters defaultExpanded={section === 'sites'}>
          <AccordionSummary expandIcon={<Box component="span">⌄</Box>}>
            <Typography variant="subtitle2">Sites & sellers</Typography>
          </AccordionSummary>
          <AccordionDetails>
            <ListingSitesLens />
            <ReaderHealthTable />
          </AccordionDetails>
        </Accordion>
      </Box>
      <Box id="discover-section-coverage" data-testid="discover-section-coverage">
        <Accordion disableGutters defaultExpanded={section === 'coverage'}>
          <AccordionSummary expandIcon={<Box component="span">⌄</Box>}>
            <Typography variant="subtitle2">Coverage</Typography>
          </AccordionSummary>
          <AccordionDetails>
            <ListingCoverageLens />
          </AccordionDetails>
        </Accordion>
      </Box>
    </Stack>
  );
}
