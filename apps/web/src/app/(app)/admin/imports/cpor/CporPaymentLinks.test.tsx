import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

import { stewardWriteAccess, useStewardWriteAccess } from '@/features/shell/stewardAccess';
import { apiGet, apiPost } from '@/lib/api';

import { CporPaymentApplied, describePaymentApply } from './CporPaymentAccount';
import type { CporLinksPreview, CporPaymentAccountData } from './cporPaymentImportApi';
import { CporPaymentLinks } from './CporPaymentLinks';

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  apiGet: vi.fn(),
  apiPost: vi.fn(),
}));
vi.mock('@/features/shell/stewardAccess', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/features/shell/stewardAccess')>()),
  useStewardWriteAccess: vi.fn(),
}));

const sum = (payments: number, cases: number, amounts: Record<string, number> = {}) =>
  ({ payments, codes: cases, cases, amounts, paid_amounts: {} });
const NOTHING: CporLinksPreview = {
  token: 'token-0', customer_not_on_case: 0, cases: [], cases_total: 0, several: [],
  groups: { exact: sum(0, 0), part: sum(0, 0), move: sum(0, 0), total: sum(0, 0), several: sum(0, 0), none: sum(4, 3, { USD: 40 }) },
};
const FOUND: CporLinksPreview = {
  ...NOTHING,
  token: 'token-1',
  customer_not_on_case: 1,
  groups: {
    ...NOTHING.groups, exact: sum(5, 3, { USD: 500 }), part: sum(2, 1, { USD: 20, ZAR: 30 }),
    total: sum(7, 4, { USD: 520, ZAR: 30 }), several: sum(3, 0, { USD: 9 }),
  },
  cases: [{ case_id: 1, case_code: 'C-1>C-2', case_name: null, status: 'settled', customers: ['Acme'], rule: 'part', ...sum(2, 1, { USD: 20 }) }],
  cases_total: 4,
  several: [{ code: 'C-5', ...sum(3, 0, { USD: 9 }), fits: [
    { case_id: 50, case_code: 'C-5>C-6', case_name: null, status: 'active', customers: ['Acme'] },
    { case_id: 51, case_code: 'C-4>C-5', case_name: null, status: 'ended', customers: ['Beta'] },
  ] }],
};

function show(first: CporLinksPreview, onlyWhenFound = false, role = 'steward') {
  vi.mocked(useStewardWriteAccess).mockReturnValue(stewardWriteAccess(role));
  let now = first;
  vi.mocked(apiGet).mockImplementation((async () => now) as never);
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  render(<QueryClientProvider client={qc}><CporPaymentLinks onlyWhenFound={onlyWhenFound} /></QueryClientProvider>);
  return { user: userEvent.setup({ delay: null }), becomes: (next: CporLinksPreview) => { now = next; } };
}

describe('payments in CIP without a case', () => {
  beforeEach(() => vi.clearAllMocks());

  it('shows how many fit, per currency, and links only after the preview, with the chosen case', async () => {
    const { user, becomes } = show(FOUND);
    expect(await screen.findByTestId('cpor-links-found')).toHaveTextContent(
      '7 payment(s) fit 4 case(s): USD 520.00 and ZAR 30.00. 3 payment(s) fit more than one case, so you choose.'
    );
    await user.click(screen.getByTestId('cpor-links-open'));
    const dialog = within(await screen.findByTestId('cpor-links-dialog'));
    expect(dialog.getByTestId('cpor-links-groups')).toHaveTextContent('One of the codes of a combined case code21USD 20.00 and ZAR 30.00');
    expect(dialog.getByText(/1 payment\(s\) have a customer that is not on the case/)).toBeInTheDocument();
    expect(dialog.getByRole('button', { name: 'Link 7 payment(s)' })).toBeEnabled();
    fireEvent.mouseDown(dialog.getByRole('combobox', { name: 'Case for C-5' }));
    expect(screen.getAllByRole('option')).toHaveLength(3);
    await user.click(screen.getByRole('option', { name: /C-4>C-5/ }));
    expect(apiPost).not.toHaveBeenCalled();
    vi.mocked(apiPost).mockResolvedValue({ payments: 10, cases: 5, moved: 0, ledger_payments_written: 2 });
    becomes(NOTHING);
    await user.click(dialog.getByRole('button', { name: 'Link 10 payment(s)' }));
    expect(await screen.findByTestId('cpor-links-done')).toHaveTextContent('10 payment(s) are linked to 5 case(s). No case status was changed.');
    expect(apiPost).toHaveBeenCalledWith('/api/v1/cpor/payment-evidence/links/apply', { token: 'token-1', confirm: true, choices: { 'C-5': 51 } });
    await waitFor(() => expect(screen.queryByTestId('cpor-links-found')).not.toBeInTheDocument());
  });

  it('says so and reads again when the payments changed since the preview', async () => {
    const { user } = show(FOUND);
    await user.click(await screen.findByTestId('cpor-links-open'));
    vi.mocked(apiPost).mockRejectedValue(new Error('The payments or the cases changed since this was shown.'));
    await user.click(await screen.findByRole('button', { name: 'Link 7 payment(s)' }));
    expect(await screen.findByTestId('cpor-links-error')).toHaveTextContent('changed since this was shown');
    await waitFor(() => expect(apiGet).toHaveBeenCalledTimes(2));
  });

  it('says when no case fits yet, and stays quiet after a case import', async () => {
    show(NOTHING);
    expect(await screen.findByTestId('cpor-links-none')).toHaveTextContent('4 payment(s) in CIP have no case (USD 40.00)');
    vi.clearAllMocks();
    document.body.innerHTML = '';
    show(NOTHING, true);
    await waitFor(() => expect(apiGet).toHaveBeenCalled());
    expect(screen.queryByTestId('cpor-links-none')).not.toBeInTheDocument();
  });

  it('lets someone without the right look, not link', async () => {
    const { user } = show(FOUND, false, 'viewer');
    await user.click(await screen.findByRole('button', { name: 'Show…' }));
    expect(await screen.findByTestId('cpor-links-confirm')).toBeDisabled();
  });
});

describe('payment apply result', () => {
  const group = (rows: number, usd: number) => ({ rows, cases: rows, amounts: { USD: usd } });
  const account = {
    with_case: group(3, 30), new_case: group(1, 10), without_case: group(2, 20), ignored: group(1, 5),
    no_case_id: group(0, 0), repeated: group(0, 0), file: group(7, 65),
  } satisfies CporPaymentAccountData;

  it('says what loads before it is confirmed', () => {
    expect(describePaymentApply(account)).toBe('6 payment(s), USD 60.00: 3 with a case, 1 with a new case, 2 without a case.');
  });

  it('shows where the rows went and which codes got no new case', () => {
    render(<CporPaymentApplied result={{
      upserted: 6, outcomes: { created: 4, updated: 1, unchanged: 1 }, shell_cases_created: 1, customer_not_on_case: 2,
      new_cases_not_made: { 'C-9': 'No customer is matched for its payments.' }, file_account: account,
    }} />);
    const result = screen.getByTestId('cpor-import-apply-result');
    expect(result).toHaveTextContent('4 payment(s) new in CIP, 1 updated, 1 unchanged. 1 new case(s) made. No case status was changed.');
    expect(result).toHaveTextContent('No new case for 1 code(s): C-9: No customer is matched for its payments.');
    expect(result).toHaveTextContent('Whole file7765.00');
  });
});
