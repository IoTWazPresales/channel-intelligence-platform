import { fireEvent, screen } from '@testing-library/react';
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

vi.mock('@/lib/api', () => ({
  apiGet: async (url: string) => {
    if (url.includes('/customers')) {
      return { items: [{ id: 18, customer_name: 'Computer Mania', customer_code: 'CM' }] };
    }
    if (url.includes('/capture-health')) {
      return {
        sites: [{ site_key: 'computermania-co-za', configured: false, setup_reason: 'The search ran out of time' }],
        exclusions: [{ customer_id: 18, site_key: 'computermania-co-za' }],
        configured: [],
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
});
