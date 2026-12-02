import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { renderWithProviders } from '@/test-utils/renderWithProviders';

import ForecastsPage from './page';

vi.mock('next/navigation', () => ({
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
  usePathname: () => '/forecasts',
}));

vi.mock('@/lib/api', () => ({
  apiGet: vi.fn(async (url: string) => {
    if (url.includes('/stock/leaves-honesty')) {
      return {
        data_unavailable: false,
        forecast: {
          title: 'Forecasts need 8 weeks of applied sell-out',
          body: '0 of 8 weeks',
        },
      };
    }
    return [];
  }),
  apiPost: vi.fn(),
  apiDelete: vi.fn(),
}));

describe('Forecasts landing', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('mounts ThinLens honesty instead of the forecast grid', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderWithProviders(
      <QueryClientProvider client={qc}>
        <ForecastsPage />
      </QueryClientProvider>,
    );
    expect(await screen.findByTestId('forecast-honesty')).toBeInTheDocument();
    expect(screen.queryByTestId('forecast-compute-from-history')).not.toBeInTheDocument();
  });
});
