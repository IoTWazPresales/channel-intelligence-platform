import type { ReactNode } from 'react';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { renderWithProviders } from '@/test-utils/renderWithProviders';

import { DiscoveryPreview } from './DiscoveryPreview';
import { ListingCaptureHealth } from './ListingCaptureHealth';
import { SiteCandidatesQueue } from './SiteCandidatesQueue';

vi.mock('next/navigation', () => ({
  usePathname: () => '/listing-capture',
  useSearchParams: () => new URLSearchParams('tab=discovery'),
  useRouter: () => ({ push: vi.fn() }),
}));

vi.mock('@/features/shell/useCurrentUser', () => ({
  useCurrentUser: () => ({ data: { id: 'u1', tenant_id: 'default', role: 'steward' } }),
}));

const state = vi.hoisted(() => ({
  candidates: [
    { id: 11, customer_id: 11, customer_name: 'Northwind Trading', domain: 'northwind.test', evidence: {} },
    { id: 12, customer_id: 12, customer_name: 'Contoso Supply', domain: 'contoso.test', evidence: {} },
  ],
  retryShouldFail: true,
  countsUnavailable: false,
  unknownDispatch: false,
  twoFailures: false,
}));

vi.mock('@/lib/api', () => ({
  safeDisplayError: (error: unknown) => (error instanceof Error ? error.message : 'Request failed'),
  apiGet: vi.fn(async (url: string) => {
    if (url.includes('/listing-capture/capture-health')) {
      return {
        data_unavailable: false,
        listings_due: 0,
        skipped_not_configured: {},
        sites: [],
        configured: [],
        exclusions: [
          { customer_id: 11, site_key: 'northwind', outcome: 'excluded', reason: 'no_site_key', reasons: ['no_site_key'], pattern_status: null },
          { customer_id: 12, site_key: 'contoso', outcome: 'excluded', reason: 'no_site_key', reasons: ['no_site_key'], pattern_status: null },
        ],
      };
    }
    if (url.includes('/customers')) {
      return {
        items: [
          { id: 11, customer_code: 'C-11', customer_name: 'Northwind Trading' },
          { id: 12, customer_code: 'C-12', customer_name: 'Contoso Supply' },
        ],
      };
    }
    if (url.includes('/site-candidates')) {
      return { items: state.candidates, no_longer_qualifies: [] };
    }
    if (url.includes('/previews/')) {
      return {
        preview_id: 'preview-one',
        status: 'done',
        progress: { done: 1, total: 1 },
        applied: {
          sites_confirmed: state.countsUnavailable ? 0 : 1,
          sites_created: state.countsUnavailable ? 0 : 1,
          sites_queued: 0,
          pages_linked: 0,
          pages_queued: 0,
          listings_linked: 0,
          listings_queued: 0,
          proposals_created: 0,
          skipped: [],
          counts_unavailable: state.countsUnavailable,
          setup_dispatches: state.twoFailures
            ? [
                { customer_id: 11, site_key: 'northwind', queued: false, reason: 'enqueue_failed', status: 'enqueue_failed' },
                { customer_id: 12, site_key: 'contoso', queued: false, reason: 'enqueue_failed', status: 'enqueue_failed' },
              ]
            : [
                {
                  customer_id: 11,
                  site_key: 'northwind',
                  queued: false,
                  reason: state.unknownDispatch ? 'dispatch_unknown' : 'enqueue_failed',
                  status: state.unknownDispatch ? 'unknown' : 'enqueue_failed',
                },
              ],
        },
        result: null,
      };
    }
    if (url.includes('/link-queue')) return { items: [] };
    return {};
  }),
  apiPost: vi.fn(async (path: string, body?: { customer_id?: number; site_key?: string }) => {
    if (path.includes('/site-candidates/')) {
      const id = Number(path.split('/site-candidates/')[1]?.split(/[/?]/)[0]);
      const row = state.candidates.find((item) => item.id === id);
      state.candidates = state.candidates.filter((item) => item.id !== id);
      return {
        id,
        status: 'confirmed',
        site_created: true,
        setup: {
          customer_id: row?.customer_id ?? id,
          site_key: row?.customer_id === 12 ? 'contoso' : 'northwind',
          queued: false,
          reason: 'enqueue_failed',
        },
      };
    }
    if (path.includes('/sites/setup')) {
      if (state.retryShouldFail) throw new Error('queue down');
      return { customer_id: body?.customer_id, site_key: body?.site_key, queued: true };
    }
    return {};
  }),
}));

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  renderWithProviders(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

describe('Confirm setup retry', () => {
  beforeEach(() => {
    state.candidates = [
      { id: 11, customer_id: 11, customer_name: 'Northwind Trading', domain: 'northwind.test', evidence: {} },
      { id: 12, customer_id: 12, customer_name: 'Contoso Supply', domain: 'contoso.test', evidence: {} },
    ];
    state.retryShouldFail = true;
    state.countsUnavailable = false;
    state.unknownDispatch = false;
    state.twoFailures = false;
  });

  it('keeps the Health retry on the confirmed pair after the candidate disappears', async () => {
    wrap(<ListingCaptureHealth />);
    fireEvent.click(await screen.findByTestId('listing-capture-health-confirm-site-11'));
    expect(await screen.findByTestId('listing-capture-health-setup-failed-11')).toHaveTextContent(
      'Customer 11 · northwind',
    );
    expect(screen.queryByTestId('listing-capture-health-setup-failed-12')).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId('listing-capture-health-retry-setup-11'));
    expect(await screen.findByText('Reader setup could not be queued. Try again.')).toBeInTheDocument();
    state.retryShouldFail = false;
    fireEvent.click(screen.getByTestId('listing-capture-health-retry-setup-11'));
    await waitFor(() => {
      expect(screen.getByTestId('listing-capture-health-setup-retried-11')).toHaveTextContent(
        'Customer 11 · northwind',
      );
    });
    expect(screen.queryByTestId('listing-capture-health-setup-failed-11')).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId('listing-capture-health-confirm-site-12'));
    expect(await screen.findByTestId('listing-capture-health-setup-failed-12')).toHaveTextContent(
      'Customer 12 · contoso',
    );
    expect(screen.queryByTestId('listing-capture-health-setup-retried-11')).not.toBeInTheDocument();
  });

  it('retries the preview pair and keeps a recovered Apply readable without skipped rows', async () => {
    wrap(
      <DiscoveryPreview
        previewId="preview-one"
        canEdit
        onDiscard={() => undefined}
      />,
    );
    expect(await screen.findByTestId('apply-setup-failed-11-northwind')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('apply-setup-retry-11-northwind'));
    expect(await screen.findByText('Reader setup could not be queued. Try again.')).toBeInTheDocument();
    state.retryShouldFail = false;
    fireEvent.click(screen.getByTestId('apply-setup-retry-11-northwind'));
    expect(await screen.findByText('Reader setup is queued for northwind.')).toBeInTheDocument();
    expect(screen.queryByTestId('apply-setup-failed-11-northwind')).not.toBeInTheDocument();
    expect(screen.queryByTestId('apply-setup-retry-11-northwind')).not.toBeInTheDocument();
  });

  it('hides numeric Apply totals when recovered counts are unavailable', async () => {
    state.countsUnavailable = true;
    wrap(
      <DiscoveryPreview
        previewId="preview-one"
        canEdit
        onDiscard={() => undefined}
      />,
    );
    expect(await screen.findByText('Saved counts could not be reloaded. The confirmed sites are kept.')).toBeInTheDocument();
    expect(screen.queryByText(/Added:/)).not.toBeInTheDocument();
    expect(screen.queryByText(/0 sites confirmed/)).not.toBeInTheDocument();
  });

  it('describes an unknown dispatch without saying the queue failed', async () => {
    state.unknownDispatch = true;
    wrap(
      <DiscoveryPreview
        previewId="preview-one"
        canEdit
        onDiscard={() => undefined}
      />,
    );
    expect(await screen.findByTestId('apply-setup-failed-11-northwind')).toHaveTextContent(
      'Reader setup status is unknown',
    );
    expect(screen.queryByText(/could not be queued/)).not.toBeInTheDocument();
  });

  it('keeps the first pair queued after a second pair is retried', async () => {
    state.twoFailures = true;
    state.retryShouldFail = false;
    wrap(
      <DiscoveryPreview
        previewId="preview-one"
        canEdit
        onDiscard={() => undefined}
      />,
    );
    fireEvent.click(await screen.findByTestId('apply-setup-retry-11-northwind'));
    expect(await screen.findByText('Reader setup is queued for northwind.')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('apply-setup-retry-12-contoso'));
    expect(await screen.findByText('Reader setup is queued for contoso.')).toBeInTheDocument();
    expect(screen.getByText('Reader setup is queued for northwind.')).toBeInTheDocument();
    expect(screen.queryByTestId('apply-setup-failed-11-northwind')).not.toBeInTheDocument();
  });

  it('retries the site-candidate pair after confirm and survives a reload of the queue', async () => {
    wrap(<SiteCandidatesQueue />);
    fireEvent.click((await screen.findAllByRole('button', { name: 'Confirm' }))[0]);
    expect(await screen.findByTestId('site-confirm-setup-failed')).toHaveTextContent('Customer 11 · northwind');
    fireEvent.click(screen.getByTestId('site-confirm-setup-retry'));
    expect(await screen.findByText('Reader setup could not be queued. Try again.')).toBeInTheDocument();
    state.retryShouldFail = false;
    fireEvent.click(screen.getByTestId('site-confirm-setup-retry'));
    expect(await screen.findByTestId('site-confirm-setup-retried')).toHaveTextContent(
      'Customer 11 · northwind',
    );
    expect(screen.queryByTestId('site-confirm-setup-failed')).not.toBeInTheDocument();
    fireEvent.click((await screen.findAllByRole('button', { name: 'Confirm' }))[0]);
    expect(await screen.findByTestId('site-confirm-setup-failed')).toHaveTextContent('Customer 12 · contoso');
    expect(screen.queryByTestId('site-confirm-setup-retried')).not.toBeInTheDocument();
  });
});
