import { describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactElement } from 'react';

import { CporPaymentImportJobResolutionSection } from './CporPaymentImportJobResolutionSection';
import { fetchCporPaymentCandidates, mapCporPaymentToken, markCporPaymentShellCase } from './cporPaymentImportApi';

vi.mock('./cporPaymentImportApi', async () => {
  const actual = await vi.importActual<typeof import('./cporPaymentImportApi')>('./cporPaymentImportApi');
  return {
    ...actual,
    fetchCporPaymentSummary: vi.fn(async () => ({
      job_id: 7,
      status: 'completed',
      stage: 'validated',
      summary: {
        row_count: 5,
        linked_case_count: 3,
        unlinked_case_count: 2,
        shell_marked_count: 0,
        customer_unresolved_count: 1,
        distributor_unresolved_count: 0,
        distinct_case_codes: 4,
        amount_sum: 900,
      },
    })),
    fetchCporPaymentCandidates: vi.fn(async (_jobId: number, entity: string) => {
      if (entity === 'customer') {
        return [{ token: 'ACME RETAIL', row_count: 2, amount_total: 500, sample_case_codes: ['C-1', 'C-2'] }];
      }
      if (entity === 'case') {
        return [
          { token: 'C-9', row_count: 1, amount_total: 400, resolved_customer_id: 3, create_shell_case: false },
        ];
      }
      return [];
    }),
    fetchCporPaymentFocus: vi.fn(async () => ({ focus_rows: [] })),
    mapCporPaymentToken: vi.fn(async () => ({})),
    markCporPaymentShellCase: vi.fn(async () => ({})),
  };
});

function renderWithClient(ui: ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

describe('CporPaymentImportJobResolutionSection', () => {
  it('uses the shared steward workspace with tab counts and the summary', async () => {
    renderWithClient(<CporPaymentImportJobResolutionSection importJobId={7} />);
    expect(screen.getByTestId('cpor-payment-loading')).toHaveTextContent('Updating payment names');
    expect(await screen.findByTestId('cpor-payment-steward-workspace-viewport-shell')).toBeInTheDocument();
    expect(await screen.findByText('ACME RETAIL')).toBeInTheDocument();
    expect(await screen.findByTestId('cpor-payment-summary')).toHaveTextContent('2 unlinked');
    await waitFor(() => expect(screen.queryByTestId('cpor-payment-loading')).not.toBeInTheDocument());
    expect(screen.getByTestId('dsi-steward-candidate-filters')).toBeInTheDocument();
  });

  it('opens the shared drawer with the search-any-record override and no invented suggestions', async () => {
    renderWithClient(<CporPaymentImportJobResolutionSection importJobId={7} />);
    await screen.findByText('ACME RETAIL');
    await userEvent.click(screen.getByTestId('cpor-payment-row-open-1'));
    const drawer = await screen.findByTestId('cpor-payment-candidate-steward-drawer');
    expect(within(drawer).getByTestId('cpor-payment-drawer-override-search')).toBeInTheDocument();
    expect(within(drawer).getByText(/no ranked suggestions/i)).toBeInTheDocument();
  });

  it('shows ranked name evidence and only maps the chosen suggestion on request', async () => {
    vi.clearAllMocks();
    const original = vi.mocked(fetchCporPaymentCandidates).getMockImplementation()!;
    vi.mocked(fetchCporPaymentCandidates).mockImplementation(async (...args) => {
      const rows = await original(...args);
      if (args[1] !== 'customer') return rows;
      return rows.map((row) => ({
        ...row,
        suggestions: [{ dim_id: 15, label: 'Acme Retail South', reason: 'prefix_match', score: 0.92 }],
      }));
    });
    try {
      renderWithClient(<CporPaymentImportJobResolutionSection importJobId={7} />);
      const open = await screen.findByTestId('cpor-payment-row-open-1', {}, { timeout: 5000 });
      expect(screen.getByText(/Suggested: Acme Retail South/)).toHaveTextContent('Shared prefix only');
      await userEvent.click(open);
      const button = await screen.findByTestId('cpor-payment-suggestion-map-15');
      expect(mapCporPaymentToken).not.toHaveBeenCalled();
      await userEvent.click(button);
      await waitFor(() => expect(mapCporPaymentToken).toHaveBeenCalledWith({
        jobId: 7, token: 'ACME RETAIL', entity: 'customer', dimId: 15, createShellCase: false,
      }));
      expect(markCporPaymentShellCase).not.toHaveBeenCalled();
    } finally {
      vi.mocked(fetchCporPaymentCandidates).mockImplementation(original);
    }
  });

  it('opens on the unlinked-cases tab filtered to ?code= and marks a shell case only on request', async () => {
    renderWithClient(<CporPaymentImportJobResolutionSection importJobId={7} focusCode="C-9" />);
    expect(await screen.findByTestId('cpor-payment-code-focus')).toHaveTextContent('C-9');
    await userEvent.click(await screen.findByTestId('cpor-payment-row-open-1'));
    const btn = await screen.findByTestId('cpor-payment-drawer-mark-shell');
    expect(markCporPaymentShellCase).not.toHaveBeenCalled();
    await userEvent.click(btn);
    await waitFor(() =>
      expect(markCporPaymentShellCase).toHaveBeenCalledWith({ jobId: 7, caseCode: 'C-9', enabled: true }),
    );
  });
});
