import { fireEvent, render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { DiscoverLinkLens, alignDiscoverSection, discoverSectionFromSearch } from './DiscoverLinkLens';
import { MarketChrome } from './MarketChrome';
import { SiteCandidatesQueue } from './SiteCandidatesQueue';

const queueState = vi.hoisted(() => ({
  data: {
    items: [] as { id: number; customer_name: string; domain: string; reason: string; evidence: Record<string, never> }[],
    no_longer_qualifies: [] as { id: number; customer_name: string; domain: string; reason: string; evidence: Record<string, never> }[],
  },
  isPending: false,
  isError: false,
  isSuccess: true,
  error: null,
  refetch: vi.fn(),
}));
const previewState = vi.hoisted(() => ({
  data: null as null | { result: { customers: unknown[] } },
}));
const decideState = vi.hoisted(() => ({
  mutate: vi.fn(),
  mutateAsync: vi.fn(),
  isPending: false,
  isError: false,
  isSuccess: false,
  error: null,
}));

vi.mock('next/navigation', () => ({
  usePathname: () => '/listing-capture',
  useSearchParams: () => new URLSearchParams('tab=discovery'),
  useRouter: () => ({ push: vi.fn() }),
}));

vi.mock('./DiscoveryLens', () => ({ DiscoveryLens: () => <div data-testid="discovery-lens" /> }));
vi.mock('./DiscoverCustomerBoard', () => ({
  DiscoverCustomerBoard: () => <div data-testid="discover-customer-board" />,
  DiscoverDroppedRows: () => <div data-testid="not-usable-rows" />,
}));
vi.mock('./MatchingRuns', () => ({ MatchingRuns: () => <div data-testid="matching-runs" /> }));
vi.mock('./ListingLinksLens', ()=> ({ ListingLinksLens: () => <div data-testid="listing-links-lens" /> }));
vi.mock('./ListingSitesLens', () => ({ ListingSitesLens: () => <div data-testid="listing-sites-lens" /> }));
vi.mock('./ListingCoverageLens', () => ({ ListingCoverageLens: () => <div data-testid="listing-coverage-lens" /> }));
vi.mock('./ListingCaptureHealth', () => ({
  ReaderHealthTable: () => <div data-testid="listing-reader-health" />,
}));
vi.mock('./discoveryApi', () => ({
  discoveryError: () => 'unavailable',
  useDiscoveryCurrent: () => ({
    data: { run: previewState.data ? { status: 'done', preview_id: 'p1' } : null },
    isPending: false,
  }),
  useDiscoveryPreview: () => ({ data: previewState.data, isPending: false, isError: false, error: null }),
  useRejectOtherSeller: () => ({ mutate: vi.fn(), isPending: false, isError: false }),
  useSiteCandidates: (status?: string) => (
    status === 'rejected'
      ? { data: { items: [], no_longer_qualifies: [] }, isPending: false, isError: false, isSuccess: true, error: null, refetch: vi.fn() }
      : queueState
  ),
  useDecideSiteCandidate: () => decideState,
  useRetryPairSetup: () => ({ mutate: vi.fn(), isPending: false, isError: false, isSuccess: false, variables: null }),
}));
vi.mock('@/features/shell/useCurrentUser', () => ({
  useCurrentUser: () => ({ data: { role: 'steward' } }),
}));

describe('Discover & link', () => {
  beforeEach(() => {
    queueState.data = { items: [], no_longer_qualifies: [] };
    previewState.data = null;
    decideState.mutateAsync.mockReset();
    decideState.mutateAsync.mockResolvedValue({});
  });

  it('keeps the sections in order', () => {
    render(<DiscoverLinkLens section="discovery" />);
    const root = screen.getByTestId('discover-link-lens');
    const ids = [
      'discover-section-run',
      'discover-section-customers',
      'discover-section-queue',
      'discover-section-links',
      'discover-section-other',
      'discover-section-sites',
      'discover-section-coverage',
    ];
    const positions = ids.map((id) => root.innerHTML.indexOf(id));
    expect(positions.every((position) => position >= 0)).toBe(true);
    expect([...positions].sort((a, b) => a - b)).toEqual(positions);
  });

  it('scrolls the page scroller to the old tab, then again after the page grows', () => {
    const scroller = document.createElement('main');
    const node = document.createElement('div');
    node.id = 'discover-section-sites';
    scroller.appendChild(node);
    document.body.appendChild(scroller);
    let scrollTop = 40;
    Object.defineProperty(scroller, 'scrollTop', {
      configurable: true,
      get: () => scrollTop,
      set: (value: number) => {
        scrollTop = value;
      },
    });
    const rect = (top: number) => ({
      top,
      bottom: top,
      left: 0,
      right: 0,
      width: 0,
      height: 0,
      x: 0,
      y: top,
      toJSON: () => ({}),
    });
    scroller.getBoundingClientRect = () => rect(100) as DOMRect;
    node.getBoundingClientRect = () => rect(640) as DOMRect;
    window.location.hash = '';
    expect(alignDiscoverSection('sites')).toBe(true);
    expect(scrollTop).toBe(580);
    node.getBoundingClientRect = () => rect(420) as DOMRect;
    expect(alignDiscoverSection('sites')).toBe(true);
    expect(scrollTop).toBe(900);
    document.body.removeChild(scroller);
  });

  it('a hash names the section instead of the old tab', () => {
    const scroller = document.createElement('main');
    const queue = document.createElement('div');
    queue.id = 'discover-section-queue';
    scroller.appendChild(queue);
    document.body.appendChild(scroller);
    let scrollTop = 0;
    Object.defineProperty(scroller, 'scrollTop', {
      configurable: true,
      get: () => scrollTop,
      set: (value: number) => {
        scrollTop = value;
      },
    });
    const rect = (top: number) => ({
      top, bottom: top, left: 0, right: 0, width: 0, height: 0, x: 0, y: top, toJSON: () => ({}),
    });
    scroller.getBoundingClientRect = () => rect(0) as DOMRect;
    queue.getBoundingClientRect = () => rect(240) as DOMRect;
    window.location.hash = '#discover-section-queue';
    expect(alignDiscoverSection('sites')).toBe(true);
    expect(scrollTop).toBe(240);
    window.location.hash = '';
    document.body.removeChild(scroller);
  });

  it('lists other retailers apart, collapsed, and never the customer\'s own candidates', () => {
    previewState.data = {
      result: {
        customers: [{
          customer_id: 7,
          customer_name: 'Fixture customer',
          candidates: [{ item_id: 'c1', domain: 'own.example.test', outcome: 'steward_queue', evidence: {} }],
          other_retailers: [
            { item_id: 'c2', domain: 'seller.example.test', outcome: 'other_seller', reason: 'Found only by a product search', evidence: {} },
            { item_id: 'c3', domain: 'gone.example.test', outcome: 'dropped', drop_reason: 'http_404', evidence: {} },
          ],
        }],
      },
    };
    render(<DiscoverLinkLens section="discovery" />);
    const section = screen.getByTestId('other-retailers');
    expect(screen.getByText('Other retailers selling these products')).toBeInTheDocument();
    expect(within(section).getByRole('button', { name: /2 retailers in the latest preview/ })).toHaveAttribute('aria-expanded', 'false');
    expect(within(section).getByTestId('other-seller-seller.example.test')).toHaveTextContent('Fixture customer · seller.example.test');
    expect(within(section).queryByText(/own\.example\.test/)).not.toBeInTheDocument();
    // Reject only where a seller was found; a page that did not load has nothing to reject.
    // The rows sit in the collapsed panel, so query by text rather than accessible name.
    expect(within(within(section).getByTestId('other-seller-seller.example.test')).getByText('Reject')).toBeInTheDocument();
    expect(within(within(section).getByTestId('other-seller-gone.example.test')).queryByText('Reject')).not.toBeInTheDocument();
  });

  it('maps the old tabs onto sections', () => {
    expect(discoverSectionFromSearch(new URLSearchParams('tab=discovery'))).toBe('discovery');
    expect(discoverSectionFromSearch(new URLSearchParams('tab=sites'))).toBe('sites');
    expect(discoverSectionFromSearch(new URLSearchParams('tab=links'))).toBe('links');
    expect(discoverSectionFromSearch(new URLSearchParams('tab=coverage'))).toBe('coverage');
  });

  it('shows the waiting count on the lens tab', () => {
    render(<MarketChrome counts={{ 'discover-link': 3 }} />);
    const tab = screen.getByRole('tab', { name: /Discover & link/ });
    expect(tab).toHaveTextContent('3');
  });
});

describe('Sites waiting', () => {
  beforeEach(() => {
    queueState.data = {
      items: [{
        id: 4,
        customer_name: 'Fixture customer',
        domain: 'shop.example.test',
        reason: 'The domain name matches this customer',
        evidence: {},
      }],
      no_longer_qualifies: [{
        id: 9,
        customer_name: 'Fixture customer',
        domain: 'other.example.test',
        reason: 'Found only by a product search',
        evidence: {},
      }],
    };
    decideState.mutateAsync.mockReset();
    decideState.mutateAsync.mockResolvedValue({});
  });

  it('asks before rejecting the rows that no longer qualify', () => {
    render(<SiteCandidatesQueue />);
    expect(screen.getByTestId('site-candidate-reason-4')).toHaveTextContent('The domain name matches this customer');
    expect(screen.getByTestId('no-longer-qualifies-9')).toHaveTextContent('other.example.test');
    fireEvent.click(screen.getByTestId('reject-stale-sites'));
    const dialog = screen.getByTestId('reject-stale-dialog');
    expect(within(dialog).getByRole('button', { name: 'Reject these 1' })).toBeInTheDocument();
    expect(decideState.mutateAsync).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Reject these 1' }));
    expect(decideState.mutateAsync).toHaveBeenCalledWith({ id: 9, action: 'reject' });
  });
});
