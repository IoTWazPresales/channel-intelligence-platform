import { fireEvent, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { describe, expect, it, vi } from 'vitest';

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

const { apiPost } = vi.hoisted(() => ({
  apiPost: vi.fn(async (_path: string, _body?: unknown) => ({ queued: true, run_at: '2026-12-20T20:00:00Z' })),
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
          { site_key: 'takealot', configured: false, setup_reason: 'Page reader is not set yet' },
        ],
        exclusions: [
          { customer_id: 18, site_key: 'computermania-co-za' },
          { customer_id: 20, site_key: 'takealot' },
        ],
        configured: [
          { customer_id: 12, site_key: 'incredible-co-za' },
        ],
        pair_setup: [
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
            configured: false,
            setup_reason: 'Page did not match the product',
            next_action: 'Open the listing and check that the page is the right product.',
            finished_at: '2026-12-20T19:00:00Z',
          },
        ],
      };
    }
    if (url.includes('status=confirmed')) {
      return { items: [{ id: 1, customer_id: 18, customer_name: 'Computer Mania', domain: 'computermania.co.za', evidence: {} }] };
    }
    if (url.includes('/site-candidates')) {
      return { items: [{ id: 4, customer_id: 18, customer_name: 'Computer Mania', domain: 'computermania.co.za', evidence: {} }], no_longer_qualifies: [] };
    }
    if (url.includes('/link-queue')) return { items: [] };
    if (url.includes('/discovery/current')) return { run: null };
    return {};
  },
  apiPost: (path: string, body?: unknown) => apiPost(path, body),
  safeDisplayError: (error: unknown) => (error instanceof Error ? error.message : 'Something went wrong.'),
}));

describe('Discover customer board', () => {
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
      '/listing-capture?tab=proposals',
    );
    fireEvent.click(screen.getByTestId('discover-customer-setup-12'));
    await waitFor(() => {
      expect(apiPost).toHaveBeenCalledWith('/api/v1/listing-capture/sites/setup', {
        customer_id: 12,
        site_key: 'incredible-co-za',
      });
    });
  });
});
