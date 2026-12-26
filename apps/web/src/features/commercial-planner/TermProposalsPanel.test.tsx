import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { TermProposalsPanel } from './TermProposalsPanel';
import { rateEvidence, typedRate } from './commercialTerms';

const { get, post, patch } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), patch: vi.fn() }));
vi.mock('@/lib/api', () => ({ apiGet: get, apiPost: post, apiPatch: patch }));

const none = { value: null, basis: null, note: 'no_evidence' };
const varies = {
  value: 0.14, basis: 'last_case', note: 'varies_by_deal', deals: 17, lines: 40, from: '2025-04-01', to: '2026-03-09',
  values: [{ value: 0.14, deals: 14, lines: 30 }, { value: 0.16, deals: 6, lines: 10 }],
  last: { value: 0.14, label: 'CASE-1', date: '2026-03-09', kind: 'case' },
};
const payload = {
  customers: [
    {
      customer_id: 7, customer_code: 'C7', customer_name: 'Customer Seven', term_id: null,
      saved: { customer_margin_pct: null, customer_rebate_pct: null, target_cover_weeks: null },
      proposed: { customer_margin_pct: varies, customer_rebate_pct: none, target_cover_weeks: none },
    },
  ],
  distributors: [],
};

const renderPanel = () =>
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <TermProposalsPanel />
    </QueryClientProvider>,
  );

describe('proposed terms', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    get.mockResolvedValue(payload);
    post.mockResolvedValue({});
  });

  it('starts empty, shows the evidence, and cannot save until margin and rebate are both known', async () => {
    renderPanel();
    fireEvent.click(await screen.findByRole('button', { name: 'Review terms for Customer Seven' }));
    const dialog = await screen.findByRole('dialog');
    const margin = within(dialog).getByTestId('term-input-margin') as HTMLInputElement;
    const rebate = within(dialog).getByTestId('term-input-rebate') as HTMLInputElement;
    expect([margin.value, rebate.value]).toEqual(['', '']);
    expect(within(dialog).getByTestId('term-evidence-margin')).toHaveTextContent('Varies deal by deal. Last similar case: 14% (CASE-1, 2026-03-09).');
    expect(within(dialog).getByTestId('term-evidence-rebate')).toHaveTextContent('No evidence');
    expect(within(dialog).queryByTestId('term-use-rebate')).toBeNull();

    fireEvent.click(within(dialog).getByTestId('term-use-margin'));
    expect(margin.value).toBe('0.14');
    expect(within(dialog).getByTestId('terms-both-needed')).toHaveTextContent('Still unknown: rebate.');
    expect(within(dialog).getByTestId('customer-terms-save')).toBeDisabled();

    fireEvent.change(rebate, { target: { value: '0.02' } });
    fireEvent.click(within(dialog).getByTestId('customer-terms-save'));
    // Cover was left unknown, so it is not sent: never 0.
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith('/api/v1/commercial-planner/customer-terms', {
        customer_id: 7, customer_margin_pct: 0.14, customer_rebate_pct: 0.02,
      }),
    );
  });

  it('shows a failed read as a failure with a retry', async () => {
    get.mockRejectedValue(new Error('boom'));
    renderPanel();
    expect(await screen.findByTestId('term-proposals-error')).toHaveTextContent('could not be loaded');
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument();
  });

  it('reads a blank field as unknown, never as 0', () => {
    expect([typedRate(''), typedRate(' '), typedRate('x'), typedRate('1'), typedRate('0')]).toEqual([null, null, null, null, 0]);
    expect(rateEvidence(undefined)).toMatch(/No evidence/);
  });
});
