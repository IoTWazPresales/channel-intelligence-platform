import { QueryClient } from '@tanstack/react-query';
import { act, render, screen } from '@testing-library/react';
import { useRef, type ReactElement } from 'react';
import { describe, expect, it } from 'vitest';

import { formatMoneyAmount, moneyFormat, setMoneyFormat, useMoneyFormat } from '@/features/settings/moneyFormat';
import { MoneyFormatScope, releaseTenantMoney } from '@/features/settings/MoneyFormatBridge';

function Probe() {
  const format = useMoneyFormat();
  return <span data-testid="money">{formatMoneyAmount(1234.5, format.primaryCurrency)}</span>;
}

function Plain() {
  return <span data-testid="plain">{formatMoneyAmount(1234.5, 'EUR')}</span>;
}

/** Same shape as the app-router slot: extra props are ignored and the page element is cached. */
function CachedSlot(props: { moneyFormatToken?: string }) {
  void props.moneyFormatToken;
  const page = useRef<ReactElement | null>(null);
  if (page.current === null) page.current = <Plain />;
  return page.current;
}

describe('useMoneyFormat', () => {
  it('re-renders money text when the tenant locale arrives', () => {
    setMoneyFormat({ locale: null, primaryCurrency: 'EUR' });
    render(<Probe />);
    expect(screen.getByTestId('money')).toHaveTextContent('EUR 1234.50');
    act(() => setMoneyFormat({ locale: 'de-DE', primaryCurrency: 'EUR' }));
    expect(screen.getByTestId('money').textContent).toBe(
      new Intl.NumberFormat('de-DE', {
        style: 'currency',
        currency: 'EUR',
        currencyDisplay: 'narrowSymbol',
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
      }).format(1234.5),
    );
  });

  it('refreshes a cached page slot that ignores extra props', () => {
    setMoneyFormat({ locale: null, primaryCurrency: 'EUR' });
    render(
      <MoneyFormatScope>
        <CachedSlot />
      </MoneyFormatScope>,
    );
    expect(screen.getByTestId('plain')).toHaveTextContent('EUR 1234.50');
    act(() => setMoneyFormat({ locale: 'de-DE', primaryCurrency: 'EUR' }));
    expect(screen.getByTestId('plain').textContent).toBe(
      new Intl.NumberFormat('de-DE', {
        style: 'currency',
        currency: 'EUR',
        currencyDisplay: 'narrowSymbol',
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
      }).format(1234.5),
    );
  });

  it('drops a locale Intl cannot format instead of throwing', () => {
    setMoneyFormat({ locale: 'en-12', primaryCurrency: 'EUR' });
    expect(moneyFormat().locale).toBeNull();
    expect(moneyFormat().primaryCurrency).toBe('EUR');
    expect(formatMoneyAmount(1234.5, 'EUR')).toBe('EUR 1234.50');
  });

  it('releases the cached profile when the session ends', () => {
    setMoneyFormat({ locale: 'de-DE', primaryCurrency: 'EUR' });
    const client = new QueryClient();
    client.setQueryData(['auth', 'tenant-commercial-profile', 'acme'], {
      formatting_locale: 'de-DE',
      currency_code: 'EUR',
    });
    releaseTenantMoney(client);
    expect(moneyFormat().locale).toBeNull();
    expect(moneyFormat().primaryCurrency).toBeNull();
    expect(client.getQueryData(['auth', 'tenant-commercial-profile', 'acme'])).toBeUndefined();
  });
});
