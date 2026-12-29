import { describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

import { apiGet } from '@/lib/api';

import { CporPaymentEvidencePanel } from './CporPaymentEvidencePanel';

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  apiGet: vi.fn(),
}));
vi.mock('@/components/EnterpriseDataGrid', () => ({ EnterpriseDataGrid: () => null }));

const customer = (id: number, name: string, owed: number | null, paid: number, more = {}) => ({
  customer_id: id, customer_name: name, owed_amount: owed, paid_amount: paid, outstanding_amount: (owed ?? 0) - paid,
  paid_other_currency: {}, payment_count: 1, on_case: true, ...more,
});
const RECON = {
  case_id: 5, case_code: 'C-1', currency_code: 'ZAR', owed_amount: 300, paid_amount: 120, outstanding_amount: 180,
  owed_amount_file: null, paid_other_currency_amount: null, paid_other_currencies: [], last_payment_date: null, credit_note_ids: [],
  recon_status: 'outstanding', flags: [], explanations: [], paid_row_count: 1, pending_row_count: 0, payment_evidence_count: 1,
};

function show(recon: object) {
  vi.mocked(apiGet).mockImplementation((async (path: string) =>
    (path.endsWith('/payment-recon') ? recon : { items: [], total: 0 })) as never);
  render(<QueryClientProvider client={new QueryClient()}><CporPaymentEvidencePanel caseId={5} /></QueryClientProvider>);
}

describe('payments of a case', () => {
  it('shows what each customer is owed and was paid, and flags one that is not on the case', async () => {
    show({ ...RECON, customers: [
      customer(1, 'Acme', 200, 100), customer(2, 'Beta', 100, 0),
      customer(3, 'Gamma', null, 20, { on_case: false, paid_other_currency: { USD: 5 } }),
    ] });
    const rows = within(await screen.findByTestId('cpor-recon-customers')).getAllByRole('row').slice(1).map((r) => r.textContent);
    expect(rows).toEqual([
      'Acme200.00100.00100.00—1', 'Beta100.000.00100.00—1', 'GammaCustomer not on this case—20.00-20.00USD 5.001',
    ]);
  });

  it('needs no table for one customer, and shows a note without asking for anything', async () => {
    show({ ...RECON, customers: [customer(1, 'Acme', 300, 120)],
      information: [{ code: 'settled_without_payment', message: 'This case is settled, and no payment is linked to it.' }] });
    expect(await screen.findByTestId('cpor-recon-info-settled_without_payment')).toHaveTextContent('no payment is linked');
    expect(screen.queryByTestId('cpor-recon-customers')).not.toBeInTheDocument();
  });
});
