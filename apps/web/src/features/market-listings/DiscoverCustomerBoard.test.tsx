import { fireEvent, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { renderWithProviders } from '@/test-utils/renderWithProviders';

import { DiscoverCustomerBoard } from './DiscoverCustomerBoard';

vi.mock('next/navigation', () => ({
  usePathname: () => '/listing-capture',
  useSearchParams: () => new URLSearchParams('tab=discovery'),
  useRouter: () => ({ push: vi.fn() }),
}));

vi.mock('@/features/shell/useCurrentUser', () => ({
  useCurrentUser: () => ({ data: { id: 'u1', tenant_id: 'default', role: 'steward' } }),
}));

vi.mock('./SiteCandidatesQueue', () => ({
  SiteCandidatesQueue: ({ customerId }: { customerId?: number }) => (
    <div data-testid={`queue-${customerId ?? 'all'}`} />
  ),
}));
vi.mock('./ListingLinksLens', () => ({
  ListingLinksLens: ({ customerId }: { customerId?: number }) => (
    <div data-testid={`links-${customerId ?? 'all'}`} />
  ),
}));

const { apiPost, healthState } = vi.hoisted(() => ({
  apiPost: vi.fn(async (_path: string, _body?: unknown) => ({ queued: true, run_at: '2026-12-20T20:00:00Z' })),
  healthState: {
    queuedTakealot: false,
    failedSecondSite: false,
    queuedPoll: false,
    runningPoll: false,
    readFailed: false,
    secondaryRunning: false,
    durableActivation: false,
    unconfiguredProposed: false,
    twoDue: false,
    replacementReview: false,
    missingPage: false,
    twoHealthySites: false,
    previewDone: false,
  },
}));

vi.mock('@/lib/api', () => ({
  apiGet: async (url: string) => {
    if (url.includes('/customers')) {
      return {
        items: [
          { id: 12, customer_name: 'Incredible Connection', customer_code: 'INC' },
          { id: 18, customer_name: 'Computer Mania', customer_code: 'CM' },
          { id: 20, customer_name: 'Takealot', customer_code: 'TAL' },
        ],
      };
    }
    if (url.includes('/capture-health')) {
      return {
        sites: [
          { site_key: 'incredible-co-za', configured: true, listings_due: 0 },
          { site_key: 'computermania-co-za', configured: false, setup_reason: 'The search ran out of time' },
          { site_key: 'takealot', configured: healthState.twoHealthySites, setup_reason: healthState.twoHealthySites ? null : 'Page reader is not set yet' },
          ...(healthState.twoHealthySites ? [{ site_key: 'takealot-marketplace', configured: true, listings_due: 2 }] : []),
        ],
        exclusions: [
          { customer_id: 18, site_key: 'computermania-co-za' },
          { customer_id: 20, site_key: 'takealot' },
          ...(healthState.failedSecondSite || healthState.secondaryRunning || healthState.unconfiguredProposed
            ? [{ customer_id: 20, site_key: 'takealot-marketplace' }]
            : []),
        ],
        configured: [
          { customer_id: 12, site_key: 'incredible-co-za' },
          ...(healthState.twoHealthySites
            ? [
                { customer_id: 20, site_key: 'takealot' },
                { customer_id: 20, site_key: 'takealot-marketplace' },
              ]
            : []),
        ],
        pair_setup: [
          ...(healthState.failedSecondSite
            ? [{
                customer_id: 20,
                site_key: 'takealot-marketplace',
                configured: false,
                listings_due: 0,
                proposed_listings: 0,
                setup_reason: 'Reader setup could not be queued',
                next_action: 'Set up the reader.',
                continuation_status: 'enqueue_failed',
              }]
            : []),
          ...(healthState.secondaryRunning
            ? [{
                customer_id: 20,
                site_key: 'takealot-marketplace',
                configured: true,
                listings_due: 2,
                proposed_listings: 0,
                setup_reason: 'Price check is running',
                next_action: 'Wait for the price check. A running check is not an observation yet.',
                continuation_status: 'finished',
                poll_status: 'running',
              }]
            : []),
          {
            customer_id: 12,
            site_key: 'incredible-co-za',
            configured: true,
            listings_due: 0,
            proposed_listings: 1,
            setup_reason: 'Product pages found. Confirm the links to start reading prices.',
            next_action: 'Confirm the product-page links to start reading prices.',
            finished_at: '2026-12-21T02:38:13Z',
          },
          {
            customer_id: 18,
            site_key: 'computermania-co-za',
            configured: false,
            setup_reason: 'The search ran out of time',
            next_action: 'Set up the reader again so the search can continue.',
            finished_at: '2026-12-20T19:00:00Z',
          },
          {
            customer_id: 20,
            site_key: 'takealot',
            pending_activation_count: healthState.durableActivation ? 1 : 0,
            setup_reason: healthState.durableActivation
              ? 'A committed listing activation is awaiting a successful price check.'
              : healthState.readFailed
              ? 'Price check could not read some listings'
              : healthState.runningPoll
              ? 'Price check is running'
              : healthState.queuedPoll
              ? 'Price check is queued'
              : healthState.queuedTakealot ? 'Reader setup is queued' : 'Page did not match the product',
            next_action: healthState.durableActivation
              ? 'Set up the reader to resume outstanding listing activation.'
              : healthState.readFailed
              ? 'Set up the reader to retry the listings that were not read.'
              : healthState.runningPoll
              ? 'Wait for the price check. A running check is not an observation yet.'
              : healthState.queuedPoll
              ? 'Wait for the price check. A queued check is not an observation yet.'
              : healthState.queuedTakealot
              ? 'Wait for reader setup to finish.'
              : 'Open the listing and check that the page is the right product.',
            finished_at: '2026-12-20T19:00:00Z',
            continuation_status: healthState.queuedTakealot
              ? 'queued'
              : healthState.queuedPoll || healthState.runningPoll || healthState.readFailed
                ? 'finished'
                : null,
            poll_status: healthState.readFailed
              ? 'read_failed'
              : healthState.runningPoll
                ? 'running'
                : healthState.queuedPoll ? 'queued' : null,
            configured: healthState.readFailed || healthState.twoDue || healthState.missingPage || healthState.twoHealthySites,
            listings_due: healthState.readFailed || healthState.twoDue || healthState.missingPage || healthState.twoHealthySites ? 2 : 0,
            dead_listing_count: healthState.missingPage ? 1 : 0,
          },
          ...(healthState.twoHealthySites
            ? [{
                customer_id: 20,
                site_key: 'takealot-marketplace',
                configured: true,
                listings_due: 2,
                proposed_listings: 0,
                setup_reason: null,
                next_action: 'None',
                continuation_status: 'finished',
                poll_status: 'complete',
              }]
            : []),
          ...(healthState.unconfiguredProposed
            ? [{
                customer_id: 20,
                site_key: 'takealot',
                configured: false,
                listings_due: 0,
                proposed_listings: 2,
                setup_reason: 'Product pages found. Confirm the links to start reading prices.',
                next_action: 'Confirm the product-page links to start reading prices.',
              }, {
                customer_id: 20,
                site_key: 'takealot-marketplace',
                configured: false,
                listings_due: 0,
                proposed_listings: 1,
                setup_reason: 'Product pages found. Confirm the links to start reading prices.',
                next_action: 'Confirm the product-page links to start reading prices.',
              }]
            : []),
        ],
      };
    }
    if (url.includes('status=confirmed')) {
      return { items: [{ id: 1, customer_id: 18, customer_name: 'Computer Mania', domain: 'computermania.co.za', evidence: {} }] };
    }
    if (url.includes('/site-candidates')) {
      return { items: [{ id: 4, customer_id: 18, customer_name: 'Computer Mania', domain: 'computermania.co.za', evidence: {} }], no_longer_qualifies: [] };
    }
    if (url.includes('/link-queue')) {
      return {
        items: healthState.replacementReview
          ? [{
              customer_id: 20,
              listing_id: healthState.twoHealthySites ? 56026 : 56025,
              listing_url: 'https://incredible.co.za/p/old',
              reason: 'changed_destination',
              site_key: healthState.twoHealthySites ? 'takealot-marketplace' : 'takealot',
            }]
          : [],
      };
    }
    if (url.includes('/discovery/current')) {
      return { run: healthState.previewDone ? { preview_id: 'p1', status: 'done' } : null };
    }
    if (url.includes('/p1')) {
      return {
        preview_id: 'p1',
        status: 'done',
        result: {
          customers: [
            { customer_id: 18, names_searched: ['Computer Mania', 'CM Stores'], candidates: [], sites: [], notes: [] },
          ],
        },
      };
    }
    return {};
  },
  apiPost: (path: string, body?: unknown) => apiPost(path, body),
  safeDisplayError: (error: unknown) => (error instanceof Error ? error.message : 'Something went wrong.'),
}));

describe('Discover customer board', () => {
  beforeEach(() => {
    healthState.queuedTakealot = false;
    healthState.failedSecondSite = false;
    healthState.queuedPoll = false;
    healthState.runningPoll = false;
    healthState.readFailed = false;
    healthState.secondaryRunning = false;
    healthState.durableActivation = false;
    healthState.unconfiguredProposed = false;
    healthState.twoDue = false;
    healthState.replacementReview = false;
    healthState.missingPage = false;
    healthState.twoHealthySites = false;
    healthState.previewDone = false;
  });

  it('shows which names were searched for the open customer', async () => {
    healthState.previewDone = true;
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderWithProviders(
      <QueryClientProvider client={client}>
        <DiscoverCustomerBoard />
      </QueryClientProvider>,
    );
    fireEvent.click(await screen.findByTestId('discover-customer-18'));
    await waitFor(() => {
      expect(screen.getByTestId('discover-customer-names-18')).toHaveTextContent(
        'Names searched in the latest preview: Computer Mania · CM Stores',
      );
    });
    // A customer the latest preview did not cover says so instead of showing nothing.
    fireEvent.click(screen.getByTestId('discover-customer-20'));
    expect(await screen.findByTestId('discover-customer-names-20')).toHaveTextContent('Run discovery');
  });

  it('shows one row with the site reason and opens the customer detail', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderWithProviders(
      <QueryClientProvider client={client}>
        <DiscoverCustomerBoard />
      </QueryClientProvider>,
    );
    const row = await screen.findByTestId('discover-customer-18');
    expect(row).toHaveTextContent('Computer Mania');
    expect(row).toHaveTextContent('computermania.co.za');
    expect(screen.getByTestId('discover-customer-status-18')).toHaveTextContent('The search ran out of time');
    expect(screen.getByTestId('discover-customer-next-18')).toHaveTextContent('Review 1');
    expect(screen.getByRole('link', { name: 'Computer Mania' })).toHaveAttribute(
      'href',
      '/admin/customers?q=Computer%20Mania',
    );
    expect(screen.getByRole('link', { name: 'computermania.co.za' })).toHaveAttribute(
      'href',
      'https://computermania.co.za',
    );
    fireEvent.click(row);
    expect(await screen.findByTestId('discover-customer-detail-18')).toBeInTheDocument();
    expect(screen.getByTestId('queue-18')).toBeInTheDocument();
    expect(screen.getByTestId('links-18')).toBeInTheDocument();
  });

  it('shows the stored pair reason and next action, and can queue reader setup', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderWithProviders(
      <QueryClientProvider client={client}>
        <DiscoverCustomerBoard />
      </QueryClientProvider>,
    );
    expect(await screen.findByTestId('discover-customer-status-20')).toHaveTextContent(
      'Page did not match the product',
    );
    expect(screen.getByTestId('discover-customer-next-20')).toHaveTextContent(
      'Open the listing and check that the page is the right product.',
    );
    fireEvent.click(screen.getByTestId('discover-customer-setup-20'));
    await waitFor(() => {
      expect(apiPost).toHaveBeenCalledWith('/api/v1/listing-capture/sites/setup', {
        customer_id: 20,
        site_key: 'takealot',
      });
    });
  });

  it('keeps refreshing a queued price check after reload', async () => {
    healthState.queuedPoll = true;
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderWithProviders(
      <QueryClientProvider client={client}>
        <DiscoverCustomerBoard />
      </QueryClientProvider>,
    );
    expect(await screen.findByTestId('discover-customer-status-20')).toHaveTextContent(
      'Price check is queued',
    );
    expect(screen.queryByTestId('discover-customer-setup-20')).not.toBeInTheDocument();
    healthState.queuedPoll = false;
  });

  it('shows a queued reader setup after reload instead of a finished reason', async () => {
    healthState.queuedTakealot = true;
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderWithProviders(
      <QueryClientProvider client={client}>
        <DiscoverCustomerBoard />
      </QueryClientProvider>,
    );
    expect(await screen.findByTestId('discover-customer-status-20')).toHaveTextContent(
      'Reader setup is queued',
    );
    expect(screen.getByTestId('discover-customer-next-20')).toHaveTextContent(
      'Wait for reader setup to finish.',
    );
    expect(screen.queryByTestId('discover-customer-setup-20')).not.toBeInTheDocument();
    healthState.queuedTakealot = false;
  });

  it('shows a failed second site and retries that pair without confirming again', async () => {
    healthState.failedSecondSite = true;
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderWithProviders(
      <QueryClientProvider client={client}>
        <DiscoverCustomerBoard />
      </QueryClientProvider>,
    );
    expect(await screen.findByTestId('discover-customer-failed-site-20')).toHaveTextContent(
      'Takealot · takealot-marketplace',
    );
    fireEvent.click(screen.getByTestId('discover-customer-setup-20'));
    await waitFor(() => {
      expect(apiPost).toHaveBeenCalledWith('/api/v1/listing-capture/sites/setup', {
        customer_id: 20,
        site_key: 'takealot-marketplace',
      });
    });
  });

  it('shows the confirm action when a configured site still has unconfirmed product pages', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderWithProviders(
      <QueryClientProvider client={client}>
        <DiscoverCustomerBoard />
      </QueryClientProvider>,
    );
    expect(await screen.findByTestId('discover-customer-status-12')).toHaveTextContent(
      'Product pages found. Confirm the links to start reading prices.',
    );
    expect(screen.getByTestId('discover-customer-next-12')).toHaveTextContent(
      'Confirm the product-page links to start reading prices.',
    );
    expect(screen.getByTestId('discover-customer-confirm-12')).toHaveAttribute(
      'href',
      '/listing-capture?tab=proposals&proposal_customer=12&proposal_site=incredible-co-za',
    );
    fireEvent.click(screen.getByTestId('discover-customer-setup-12'));
    await waitFor(() => {
      expect(apiPost).toHaveBeenCalledWith('/api/v1/listing-capture/sites/setup', {
        customer_id: 12,
        site_key: 'incredible-co-za',
      });
    });
  });

  it('refreshes a mounted queued price check to running, failure and targeted retry', async () => {
    healthState.queuedPoll = true;
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderWithProviders(
      <QueryClientProvider client={client}>
        <DiscoverCustomerBoard />
      </QueryClientProvider>,
    );
    expect(await screen.findByTestId('discover-customer-status-20')).toHaveTextContent(
      'Price check is queued',
    );
    healthState.queuedPoll = false;
    healthState.runningPoll = true;
    await waitFor(() => expect(screen.getByTestId('discover-customer-status-20')).toHaveTextContent(
      'Price check is running',
    ), { timeout: 6500 });
    expect(screen.queryByTestId('discover-customer-setup-20')).not.toBeInTheDocument();
    healthState.runningPoll = false;
    healthState.readFailed = true;
    await waitFor(() => expect(screen.getByTestId('discover-customer-status-20')).toHaveTextContent(
      'Price check could not read some listings',
    ), { timeout: 6500 });
    expect(screen.getByTestId('discover-customer-setup-20')).toHaveTextContent(
      'Set up reader for takealot',
    );
    apiPost.mockImplementationOnce(async () => {
      healthState.readFailed = false;
      healthState.queuedPoll = true;
      return { queued: true, run_at: '2026-12-21T10:00:00Z' };
    });
    fireEvent.click(screen.getByTestId('discover-customer-setup-20'));
    await waitFor(() => {
      expect(apiPost).toHaveBeenLastCalledWith('/api/v1/listing-capture/sites/setup', {
        customer_id: 20, site_key: 'takealot',
      });
      expect(screen.getByTestId('discover-customer-status-20')).toHaveTextContent('Price check is queued');
      expect(screen.queryByTestId('discover-customer-setup-20')).not.toBeInTheDocument();
    });
  }, 20_000);

  it('selects a secondary site whose price check is still running', async () => {
    healthState.secondaryRunning = true;
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderWithProviders(
      <QueryClientProvider client={client}>
        <DiscoverCustomerBoard />
      </QueryClientProvider>,
    );
    expect(await screen.findByTestId('discover-customer-status-20')).toHaveTextContent(
      'Price check is running',
    );
    expect(screen.queryByTestId('discover-customer-setup-20')).not.toBeInTheDocument();
    expect(screen.getByTestId('discover-customer-setup-20-takealot')).toHaveTextContent('Set up reader for takealot');
  });

  it('offers confirm for unconfigured pairs and keeps each site selection separate', async () => {
    healthState.unconfiguredProposed = true;
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderWithProviders(
      <QueryClientProvider client={client}>
        <DiscoverCustomerBoard />
      </QueryClientProvider>,
    );
    expect(await screen.findByTestId('discover-customer-confirm-20')).toHaveAttribute(
      'href',
      '/listing-capture?tab=proposals&proposal_customer=20&proposal_site=takealot',
    );
    expect(screen.getByTestId('discover-customer-confirm-20-takealot-marketplace')).toHaveAttribute(
      'href',
      '/listing-capture?tab=proposals&proposal_customer=20&proposal_site=takealot-marketplace',
    );
    expect(screen.getByTestId('discover-customer-setup-20')).toBeInTheDocument();
    healthState.unconfiguredProposed = false;
  });

  it('keeps Search more product pages after two listings are due', async () => {
    healthState.twoDue = true;
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderWithProviders(
      <QueryClientProvider client={client}>
        <DiscoverCustomerBoard />
      </QueryClientProvider>,
    );
    expect(await screen.findByTestId('discover-customer-setup-20')).toHaveTextContent('Search more product pages');
    healthState.twoDue = false;
  });

  it('surfaces the moved listing and replacement review action', async () => {
    healthState.replacementReview = true;
    healthState.readFailed = true;
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderWithProviders(
      <QueryClientProvider client={client}>
        <DiscoverCustomerBoard />
      </QueryClientProvider>,
    );
    expect(await screen.findByTestId('discover-customer-status-20')).toHaveTextContent('A product page moved');
    expect(screen.getByTestId('discover-customer-next-20')).toHaveTextContent('Review replacement page for listing 56025 on takealot');
    expect(screen.getByTestId('discover-customer-setup-20')).toHaveTextContent('Search more product pages');
    healthState.replacementReview = false;
    healthState.readFailed = false;
  });

  it('distinguishes a missing product page from reader setup failure', async () => {
    healthState.missingPage = true;
    healthState.readFailed = true;
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderWithProviders(
      <QueryClientProvider client={client}>
        <DiscoverCustomerBoard />
      </QueryClientProvider>,
    );
    expect(await screen.findByTestId('discover-customer-status-20')).toHaveTextContent('A product page is missing');
    expect(screen.getByTestId('discover-customer-next-20')).toHaveTextContent('Search more product pages to find the replacement.');
    expect(screen.getByTestId('discover-customer-setup-20')).toHaveTextContent('Search more product pages');
    healthState.missingPage = false;
    healthState.readFailed = false;
  });

  it('keeps Search more on each healthy site and binds a move to the second site', async () => {
    healthState.twoHealthySites = true;
    healthState.replacementReview = true;
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderWithProviders(
      <QueryClientProvider client={client}>
        <DiscoverCustomerBoard />
      </QueryClientProvider>,
    );
    expect(await screen.findByTestId('discover-customer-status-20')).toHaveTextContent('A product page moved');
    expect(screen.getByTestId('discover-customer-next-20')).toHaveTextContent(
      'Review replacement page for listing 56026 on takealot-marketplace',
    );
    expect(screen.getByTestId('discover-customer-setup-20')).toHaveTextContent('Search more product pages for takealot');
    fireEvent.click(screen.getByTestId('discover-customer-setup-20-takealot-marketplace'));
    await waitFor(() => {
      expect(apiPost).toHaveBeenCalledWith('/api/v1/listing-capture/sites/setup', {
        customer_id: 20,
        site_key: 'takealot-marketplace',
      });
    });
    healthState.twoHealthySites = false;
    healthState.replacementReview = false;
  });

  it('offers exact-pair recovery for a saved activation with missing dispatch evidence', async () => {
    healthState.durableActivation = true;
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderWithProviders(<QueryClientProvider client={client}><DiscoverCustomerBoard /></QueryClientProvider>);
    expect(await screen.findByTestId('discover-customer-status-20')).toHaveTextContent('A committed listing activation is awaiting a successful price check.');
    fireEvent.click(screen.getByTestId('discover-customer-setup-20'));
    await waitFor(() => expect(apiPost).toHaveBeenLastCalledWith('/api/v1/listing-capture/sites/setup', {
      customer_id: 20, site_key: 'takealot',
    }));
  });
});
