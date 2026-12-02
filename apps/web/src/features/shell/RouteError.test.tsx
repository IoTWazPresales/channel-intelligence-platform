import { screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { renderWithProviders } from '@/test-utils/renderWithProviders';

import RouteError from './RouteError';

describe('RouteError', () => {
  it('shows a contained message and not the Next.js application error page', () => {
    const reset = vi.fn();
    renderWithProviders(<RouteError error={new Error('Cannot read properties of null')} reset={reset} />);
    expect(screen.getByTestId('route-error')).toHaveTextContent('This page hit an unexpected error.');
    expect(screen.queryByText(/Application error/)).not.toBeInTheDocument();
    screen.getByRole('button', { name: 'Try again' }).click();
    expect(reset).toHaveBeenCalledOnce();
  });

  it('shows the settings notice when the error is a missing tenant setting', () => {
    renderWithProviders(<RouteError error={new Error('currency_not_configured')} reset={vi.fn()} />);
    expect(screen.getByTestId('tenant-config-notice')).toHaveTextContent('Currency is not set.');
    expect(screen.queryByTestId('route-error')).not.toBeInTheDocument();
  });
});