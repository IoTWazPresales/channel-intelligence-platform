import React from 'react';
import { screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { renderWithProviders } from '@/test-utils/renderWithProviders';

import { useBriefSignals } from '@/features/shell/useBriefSignals';

import { FundingChrome } from './FundingChrome';

// Stands in for the app shell, which reads brief/signals on every page through the same hook.
function ShellBriefReader() {
  useBriefSignals();
  return null;
}

vi.mock('next/navigation', () => ({
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
  usePathname: () => '/promotions/claims',
}));

const { gate, urls, settlementBody } = vi.hoisted(() => ({
  gate: { release: null as null | (() => void) },
  urls: [] as string[],
  settlementBody: { current: null as null | Record<string, unknown> },
}));

const casesPage = {
  items: [],
  total: 80,
  page: 1,
  page_size: 1,
  status_counts: { draft: 2, proposed: 1, approved: 0, active: 3, ended: 74, settled: 0 },
};

vi.mock('@/lib/api', () => ({
  apiGet: (url: string) => {
    urls.push(url);
    if (url.includes('/api/v1/cpor/cases?')) {
      return new Promise((resolve) => {
        gate.release = () => resolve(casesPage);
      });
    }
    if (url.includes('/api/v1/cpor/settlement/book')) {
      return Promise.resolve(settlementBody.current ?? {});
    }
    return Promise.resolve({});
  },
  apiPost: vi.fn(),
}));

describe('FundingChrome header counts (N9, live audit 2026-11-19)', () => {
  beforeEach(() => {
    gate.release = null;
    urls.length = 0;
    settlementBody.current = null;
  });

  it('shares the brief/signals request with the app shell (one call) and skips portfolio when the header is hidden', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderWithProviders(
      <QueryClientProvider client={qc}>
        <ShellBriefReader />
        <FundingChrome hideDomainHeader />
      </QueryClientProvider>,
    );
    await waitFor(() => expect(urls.some((u) => u.includes('/api/v1/cpor/settlement/book'))).toBe(true));
    expect(urls.filter((u) => u === '/api/v1/brief/signals')).toHaveLength(1);
    expect(urls.some((u) => u.includes('/cpor/intelligence/portfolio'))).toBe(false);
  });

  it('shows a loading marker, never 0, until the case counts arrive', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderWithProviders(
      <QueryClientProvider client={qc}>
        <FundingChrome />
      </QueryClientProvider>,
    );
    expect(await screen.findByText(/Loading counts…/)).toBeInTheDocument();
    expect(screen.queryByText(/0 ended/)).not.toBeInTheDocument();
    expect(screen.queryByText(/0 live/)).not.toBeInTheDocument();

    await waitFor(() => expect(gate.release).not.toBeNull());
    gate.release?.();
    expect(await screen.findByText(/74 ended/)).toBeInTheDocument();
    expect(screen.getByText(/3 live/)).toBeInTheDocument();
    expect(screen.queryByText(/Loading counts…/)).not.toBeInTheDocument();
  });

  it('shows the book total when currency is unset and does not throw', async () => {
    settlementBody.current = {
      book_total: 1_200_000,
      currency_code: null,
      currency_not_configured: true,
    };
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderWithProviders(
      <QueryClientProvider client={qc}>
        <FundingChrome />
      </QueryClientProvider>,
    );
    await waitFor(() => expect(gate.release).not.toBeNull());
    gate.release?.();
    expect(await screen.findByText(/book 1\.2m/)).toBeInTheDocument();
    expect(screen.queryByText(/book R1\.2m/)).not.toBeInTheDocument();
  });
});
