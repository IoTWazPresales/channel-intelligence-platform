'use client';

import { Alert, Box, Button, Divider, MenuItem, Stack, TextField, Typography } from '@mui/material';
import { useState } from 'react';

import { EntitySearchAutocomplete } from '@/features/commercial-planner/EntitySearchAutocomplete';
import { useCurrentUser } from '@/features/shell/useCurrentUser';
import { Panel } from '@/features/workbench-ui/Panel';

import {
  customerLabel, type CustomerPick, discoveryError, discoveryRunActive, fetchDiscoveryCustomerOptions, previewAllowed,
  previewBlockReason, previewIdFromConflict, type PreviewRequest, useCancelDiscoveryPreview, useDiscoveryCapabilities,
  useDiscoveryCurrent, useStartDiscoveryPreview, useUnlinkedSites, visiblePreviewId, waitText,
} from './discoveryApi';
import { DiscoveryPreview } from './DiscoveryPreview';
import { SiteCandidatesQueue } from './SiteCandidatesQueue';

export function DiscoveryLens({ includeQueue = true }: { includeQueue?: boolean }) {
  const me = useCurrentUser();
  const canEdit = me.data?.role === 'admin' || me.data?.role === 'steward';
  return (
    <DiscoveryWorkspace
      key={`${me.data?.tenant_id}:${me.data?.id}`}
      canEdit={canEdit}
      includeQueue={includeQueue}
    />
  );
}

function DiscoveryWorkspace({ canEdit, includeQueue }: { canEdit: boolean; includeQueue: boolean }) {
  const capabilities = useDiscoveryCapabilities();
  const current = useDiscoveryCurrent();
  const start = useStartDiscoveryPreview();
  const cancel = useCancelDiscoveryPreview();
  const [customer, setCustomer] = useState<CustomerPick | null>(null);
  const [siteCustomer, setSiteCustomer] = useState<CustomerPick | null>(null);
  const [unlinkedCustomer, setUnlinkedCustomer] = useState<CustomerPick | null>(null);
  const [unlinkedSite, setUnlinkedSite] = useState('');
  const unlinkedSites = useUnlinkedSites(unlinkedCustomer?.id ?? null);
  const [domain, setDomain] = useState('');
  const [previewId, setPreviewId] = useState<string | null>(null);
  const [dismissedId, setDismissedId] = useState<string | null>(null);
  const run = current.data?.run ?? null;
  const running = discoveryRunActive(run?.status);
  const activeId = visiblePreviewId(previewId, run, dismissedId);
  const busy = start.isPending || running;
  const gateOpts = {
    busy,
    capabilitiesLoading: capabilities.isPending,
    capabilitiesError: capabilities.isError,
    customerPicked: Boolean(customer),
    siteCustomerPicked: Boolean(siteCustomer),
    domainFilled: Boolean(domain.trim()),
    unlinkedCustomerPicked: Boolean(unlinkedCustomer),
    unlinkedSiteFilled: Boolean(unlinkedSite.trim()),
  };
  const disabled = (scope: PreviewRequest['scope']) =>
    !previewAllowed(capabilities.data, scope, gateOpts);
  const blockReason = (scope: PreviewRequest['scope']) => {
    const reason = previewBlockReason(capabilities.data, scope, gateOpts);
    if (!reason) return null;
    if (capabilities.data && !capabilities.data.live_fetch) return null;
    return reason;
  };
  const begin = (request: PreviewRequest) =>
    start.mutate(request, {
      onSuccess: (response) => {
        setDismissedId(null);
        setPreviewId(response.preview_id);
      },
      onError: (error) => {
        const existing = previewIdFromConflict(error);
        if (!existing) return;
        setDismissedId(null);
        setPreviewId(existing);
        start.reset();
      },
    });
  const started = run?.created_at ? new Date(run.created_at) : null;
  const startedLabel = started && !Number.isNaN(started.getTime()) ? started.toLocaleTimeString() : null;
  const who = run?.started_by?.name || run?.started_by?.id || null;
  const conflictOnly = start.isError && previewIdFromConflict(start.error);

  return (
    <Stack spacing={2} sx={{ mt: 2, minWidth: 0 }} data-testid="discovery-lens">
      <Typography variant="body2" color="text.secondary">
        Find customer sites and product pages. Preview checks the evidence; Apply saves only after you review it.
      </Typography>
      {capabilities.isPending ? <Typography variant="body2">Checking discovery availability…</Typography> : null}
      {capabilities.isError ? (
        <Alert severity="error" action={<Button color="inherit" onClick={() => void capabilities.refetch()}>Retry</Button>}>
          Discovery availability could not be loaded. {discoveryError(capabilities.error)}
        </Alert>
      ) : null}
      {capabilities.data?.settings.missing.length ? (
        <Alert severity="warning" action={<Button color="inherit" href="/settings#discovery">Settings → Discovery</Button>}>
          Discovery needs the tenant country and domain endings. Set them in Settings → Discovery.
        </Alert>
      ) : null}
      {capabilities.data && !capabilities.data.live_fetch ? (
        <Alert severity="info">
          Live page checking is off on this server. Set CIP_LISTING_LIVE_FETCH in apps/api/.env (or enable it on the worker)
          so Discover can run previews.
        </Alert>
      ) : null}
      {start.isError && !conflictOnly ? <Alert severity="error">{discoveryError(start.error)}</Alert> : null}
      {canEdit ? (
        <Panel title="Start a discovery" subtitle="Nothing is saved by any Preview button.">
          <Stack spacing={1.5} divider={<Divider />}>
            {running && activeId ? (
              <Stack direction="row" spacing={1} alignItems="center" justifyContent="space-between">
                <Typography variant="body2" data-testid="discovery-running">
                  {run?.status === 'queued'
                    ? waitText(run.waiting_for)
                    : `Running since ${startedLabel ?? 'the start of this preview'}`}
                  {who ? ` · ${who}` : ''}
                  {run && run.progress.total > 0 ? ` · ${run.progress.done} of ${run.progress.total}` : ''}
                </Typography>
                <Button variant="outlined" color="warning" disabled={cancel.isPending || !run?.preview_id}
                  onClick={() => run?.preview_id && cancel.mutate(run.preview_id)}>Cancel</Button>
              </Stack>
            ) : null}
            <Stack spacing={1}>
              <Typography variant="subtitle2">Discover for one customer</Typography>
              <Stack direction={{ xs: 'column', md: 'row' }} spacing={1} alignItems={{ md: 'flex-start' }}>
                <Box sx={{ flex: 1, minWidth: 0 }}>
                  <EntitySearchAutocomplete<CustomerPick> label="Customer to discover" size="small"
                    value={customer} onChange={setCustomer} fetchOptions={fetchDiscoveryCustomerOptions}
                    getOptionLabel={customerLabel} disabled={busy} />
                </Box>
                <Button variant="outlined" aria-label="Discover one customer" disabled={disabled('customer')}
                  onClick={() => customer && begin({ scope: 'customer', customer_id: customer.id })}>Discover</Button>
              </Stack>
              {blockReason('customer') ? (
                <Typography variant="caption" color="text.secondary" data-testid="discover-customer-reason">
                  {blockReason('customer')}
                </Typography>
              ) : null}
            </Stack>
            <Stack spacing={0.5}>
              <Stack direction="row" spacing={2} alignItems="center" justifyContent="space-between">
                <Typography variant="subtitle2">Discover for all reporting customers</Typography>
                <Button variant="outlined" aria-label="Discover all reporting customers" disabled={disabled('reporting')}
                  onClick={() => begin({ scope: 'reporting' })}>Discover</Button>
              </Stack>
              <Typography variant="caption" color="text.secondary">Customers that already have a confirmed site are skipped.</Typography>
              {blockReason('reporting') ? (
                <Typography variant="caption" color="text.secondary" data-testid="discover-reporting-reason">
                  {blockReason('reporting')}
                </Typography>
              ) : null}
            </Stack>
            <Stack spacing={1}>
              <Typography variant="subtitle2">Add a site to monitor</Typography>
              <Typography variant="caption" color="text.secondary">Choose any customer, including one that does not report, and enter a domain.</Typography>
              <Stack direction={{ xs: 'column', md: 'row' }} spacing={1} alignItems={{ md: 'flex-start' }}>
                <Box sx={{ flex: 1, minWidth: 0 }}>
                  <EntitySearchAutocomplete<CustomerPick> label="Customer for this site" size="small"
                    value={siteCustomer} onChange={setSiteCustomer} fetchOptions={fetchDiscoveryCustomerOptions}
                    getOptionLabel={customerLabel} disabled={busy} />
                </Box>
                <TextField size="small" label="Domain" value={domain} disabled={busy}
                  onChange={(event) => setDomain(event.target.value)}
                  helperText="Host name only, such as shop.example.test" sx={{ flex: 1 }} />
                <Button variant="outlined" aria-label="Discover a site" disabled={disabled('domain')}
                  onClick={() => siteCustomer && begin({ scope: 'domain', customer_id: siteCustomer.id, domain: domain.trim() })}>Discover</Button>
              </Stack>
              {blockReason('domain') ? (
                <Typography variant="caption" color="text.secondary">{blockReason('domain')}</Typography>
              ) : null}
            </Stack>
            <Stack spacing={1}>
              <Typography variant="subtitle2">Link listings with no product</Typography>
              <Typography variant="caption" color="text.secondary">Optional. Matching runs by itself; use this to check one customer and one site again now.</Typography>
              <Stack direction={{ xs: 'column', md: 'row' }} spacing={1} alignItems={{ md: 'flex-start' }}>
                <Box sx={{ flex: 1, minWidth: 0 }}>
                  <EntitySearchAutocomplete<CustomerPick> label="Customer for unlinked listings" size="small"
                    value={unlinkedCustomer} fetchOptions={fetchDiscoveryCustomerOptions}
                    onChange={(row) => { setUnlinkedCustomer(row); setUnlinkedSite(''); }}
                    getOptionLabel={customerLabel} disabled={busy} />
                </Box>
                <TextField select size="small" label="Site" value={unlinkedSite} sx={{ flex: 1 }}
                  disabled={busy || !unlinkedSites.data?.items.length}
                  onChange={(event) => setUnlinkedSite(event.target.value)}
                  helperText={unlinkedSites.isError
                    ? 'The sites could not be loaded.'
                    : unlinkedSites.data && unlinkedSites.data.items.length === 0
                      ? 'This customer has no listings without a product.'
                      : 'Sites where this customer has listings without a product'}>
                  {(unlinkedSites.data?.items ?? []).map((row) => (
                    <MenuItem key={row.site_key} value={row.site_key}>{row.display_name} ({row.unlinked})</MenuItem>
                  ))}
                </TextField>
                <Button variant="outlined" aria-label="Discover listings with no product" disabled={disabled('unlinked_listings')}
                  onClick={() => unlinkedCustomer && unlinkedSite.trim() && begin({
                    scope: 'unlinked_listings', customer_id: unlinkedCustomer.id, site_key: unlinkedSite.trim(),
                  })}>Discover</Button>
              </Stack>
              {blockReason('unlinked_listings') ? (
                <Typography variant="caption" color="text.secondary">{blockReason('unlinked_listings')}</Typography>
              ) : null}
            </Stack>
          </Stack>
        </Panel>
      ) : <Alert severity="info">A steward can start previews and save discovery results.</Alert>}
      {activeId ? (
        <DiscoveryPreview key={activeId} previewId={activeId} canEdit={canEdit}
          providers={capabilities.data?.providers} onDiscard={() => {
            setDismissedId(activeId);
            setPreviewId(null);
            start.reset();
          }} />
      ) : null}
      {includeQueue ? <SiteCandidatesQueue /> : null}
    </Stack>
  );
}
