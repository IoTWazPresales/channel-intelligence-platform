import { QueryClient, QueryClientProvider, useMutation, useQuery } from '@tanstack/react-query';
import { fireEvent, screen } from '@testing-library/react';
import { useEffect, useState, type ReactNode } from 'react';
import { describe, expect, it } from 'vitest';

import { renderWithProviders } from '@/test-utils/renderWithProviders';

import {
  notConfiguredCodes,
  ObservedTenantConfigNotice,
  TenantConfigNotice,
  userFacingError,
} from './TenantConfigNotice';

describe('notConfiguredCodes', () => {
  it('reads a top-level flag and an error message, and ignores nested rows', () => {
    expect(notConfiguredCodes({ currency_not_configured: true, book_total: 10 })).toEqual([
      'currency_not_configured',
    ]);
    expect(notConfiguredCodes(new Error('reporting_timezone_not_configured'))).toEqual([
      'reporting_timezone_not_configured',
    ]);
    expect(notConfiguredCodes({ items: [{ currency_not_configured: true }] })).toEqual([]);
    expect(notConfiguredCodes({ ok: true })).toEqual([]);
  });
});

describe('TenantConfigNotice', () => {
  it('renders nothing when nothing is missing', () => {
    renderWithProviders(<TenantConfigNotice codes={[]} />);
    expect(screen.queryByTestId('tenant-config-notice')).not.toBeInTheDocument();
  });

  it('names the missing setting and links to Settings', () => {
    renderWithProviders(<TenantConfigNotice codes={['currency_not_configured', 'vat_rate_not_configured']} />);
    const notice = screen.getByTestId('tenant-config-notice');
    expect(notice).toHaveTextContent('Currency is not set.');
    expect(notice).toHaveTextContent('VAT rate is not set.');
    expect(screen.getByRole('link', { name: 'Open Settings' })).toHaveAttribute('href', '/settings');
  });
});

describe('userFacingError', () => {
  it('turns a config code into a sentence and leaves other errors alone', () => {
    expect(userFacingError(new Error('currency_not_configured'))).toBe('Currency is not set.');
    expect(userFacingError(new Error('Case is locked'))).toBe('Case is locked');
  });
});

function FlagProbe() {
  useQuery({
    queryKey: ['settlement', 'book'],
    queryFn: async () => ({ currency_not_configured: true, book_total: 1 }),
  });
  return null;
}

function ErrorProbe() {
  useQuery({
    queryKey: ['sell-through', 'filters'],
    queryFn: async () => {
      throw new Error('reporting_timezone_not_configured');
    },
    retry: false,
  });
  return null;
}

function MutationRunner() {
  const mutation = useMutation({
    mutationFn: async () => {
      throw new Error('vat_rate_not_configured');
    },
  });
  const mutate = mutation.mutate;
  useEffect(() => {
    mutate();
  }, [mutate]);
  return null;
}

function MutationProbe() {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" onClick={() => setOpen(true)}>
        Open
      </button>
      {open ? <MutationRunner /> : null}
    </>
  );
}

function renderObserved(child: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return renderWithProviders(
    <QueryClientProvider client={client}>
      <ObservedTenantConfigNotice />
      {child}
    </QueryClientProvider>,
  );
}

describe('ObservedTenantConfigNotice', () => {
  it('shows a currency flag from the query the page is watching', async () => {
    renderObserved(<FlagProbe />);
    expect(await screen.findByTestId('tenant-config-notice')).toHaveTextContent('Currency is not set.');
  });

  it('does not ask for the optional company margins on every page', async () => {
    const client = new QueryClient();
    client.setQueryData(['profile'], { profit_reservation_margins_not_configured: true, vat_rate_not_configured: true });
    function Profile() {
      useQuery({ queryKey: ['profile'], queryFn: async () => ({}), staleTime: Infinity });
      return null;
    }
    renderWithProviders(
      <QueryClientProvider client={client}>
        <ObservedTenantConfigNotice />
        <Profile />
      </QueryClientProvider>,
    );
    const notice = await screen.findByTestId('tenant-config-notice');
    expect(notice).toHaveTextContent('VAT rate is not set.');
    expect(notice).not.toHaveTextContent('margins');
  });

  it('shows a timezone error from the query the page is watching', async () => {
    renderObserved(<ErrorProbe />);
    expect(await screen.findByTestId('tenant-config-notice')).toHaveTextContent('Reporting timezone is not set.');
  });

  it('shows a VAT error from the mutation in progress', async () => {
    renderObserved(<MutationProbe />);
    fireEvent.click(screen.getByRole('button', { name: 'Open' }));
    expect(await screen.findByTestId('tenant-config-notice')).toHaveTextContent('VAT rate is not set.');
  });

  it('drops a mutation error once that screen unmounts', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    const first = renderWithProviders(
      <QueryClientProvider client={client}>
        <ObservedTenantConfigNotice />
        <MutationProbe />
      </QueryClientProvider>,
    );
    fireEvent.click(screen.getByRole('button', { name: 'Open' }));
    expect(await screen.findByTestId('tenant-config-notice')).toHaveTextContent('VAT rate is not set.');
    first.unmount();
    renderWithProviders(
      <QueryClientProvider client={client}>
        <ObservedTenantConfigNotice />
      </QueryClientProvider>,
    );
    expect(screen.queryByTestId('tenant-config-notice')).not.toBeInTheDocument();
  });

  it('does not show a cached mutation error that no screen is watching', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    const mutation = client.getMutationCache().build(client, {
      mutationFn: async () => {
        throw new Error('currency_not_configured');
      },
    });
    await mutation.execute(undefined).catch(() => undefined);
    renderWithProviders(
      <QueryClientProvider client={client}>
        <ObservedTenantConfigNotice />
      </QueryClientProvider>,
    );
    expect(screen.queryByTestId('tenant-config-notice')).not.toBeInTheDocument();
  });
});
