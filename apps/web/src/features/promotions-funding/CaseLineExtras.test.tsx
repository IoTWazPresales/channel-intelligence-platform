import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ReactElement } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { CaseCustomerCell, CaseCustomersPanel, VoidedLinesPanel, VoidLineDialog } from './CaseLineExtras';
import { customerRows } from './planner/customerRows';
import { buildTimeline, orderByCustomer } from './plannerLayout/timelineModel';
import type { CaseCustomerShare, CporVoidedLine } from './types';
import { apiPost } from '@/lib/api';

vi.mock('@/lib/api', async (load) => ({ ...(await load<object>()), apiPost: vi.fn() }));

const share = (id: number, name: string, planned: number): CaseCustomerShare => ({
  customer_id: id, customer_code: `C${id}`, customer_name: name, line_count: 1, estimate_qty: planned, result_qty: planned,
  ttl_support_zar: planned * 10, ttl_support_usd: planned, ttl_result: planned * 10,
});
const line = {
  id: 723, product_id: 1, product_sku: 'SKU1', product_name: 'Laptop', customer_id: 2, customer_name: 'HiFi', estimate_qty: 9,
  ttl_support: 90, flags: [], voided_at: '2026-12-28T20:00:00+00:00', voided_by: 'Sam', void_reason: 'Loaded twice.',
} as unknown as CporVoidedLine;

const show = (ui: ReactElement) => render(<QueryClientProvider client={new QueryClient()}>{ui}</QueryClientProvider>);

beforeEach(() => vi.mocked(apiPost).mockReset().mockResolvedValue({}));

describe('a case of several customers', () => {
  it('says in a narrow list cell that there are more customers, and names them', () => {
    const row = { id: 1, case_code: 'C1', status: 'ended', customer_name: 'IC, HiFi', customers: [share(1, 'IC', 30), share(2, 'HiFi', 12)] };
    const { rerender } = show(<CaseCustomerCell row={row} />);
    expect(screen.getByTitle('IC, HiFi')).toHaveTextContent('IC+1');
    rerender(<CaseCustomerCell row={{ ...row, customer_name: 'IC', customers: [share(1, 'IC', 30)] }} />);
    expect(screen.queryByText('+1')).toBeNull();
  });

  it('shows each customer with its part, and the parts add up', () => {
    show(<CaseCustomersPanel customers={[share(1, 'IC', 30), share(2, 'HiFi', 12)]} currency="ZAR" />);
    const table = screen.getByTestId('case-customers');
    expect(within(table).getByRole('rowheader', { name: 'IC' })).toBeInTheDocument();
    expect(within(table).getByRole('rowheader', { name: 'HiFi' })).toBeInTheDocument();
    expect(within(table).getByRole('row', { name: /Whole case 2 42 42/ })).toBeInTheDocument();
  });

  it('shows nothing extra for one customer', () => {
    show(<CaseCustomersPanel customers={[share(1, 'IC', 30)]} currency="ZAR" />);
    expect(screen.queryByTestId('case-customers')).not.toBeInTheDocument();
  });

  it('is on the timeline under each of its customers', () => {
    const model = buildTimeline(
      [{
        id: 7, case_code: 'C7', customer_name: 'IC, HiFi', status: 'ended', window_start: '2026-05-01', window_end: '2026-05-20',
        customers: [{ customer_name: 'IC' }, { customer_name: 'HiFi' }],
      }],
      '2026-05-10',
    );
    expect(customerRows(model.bars).map((r) => [r.customer, r.bars.length])).toEqual([['HiFi', 1], ['IC', 1]]);
    expect(orderByCustomer(model.bars).map((r) => [r.customer, r.firstOfCustomer])).toEqual([['HiFi', true], ['IC', true]]);
  });
});

describe('voided lines', () => {
  it('shows who, when and why, and restores', async () => {
    show(<VoidedLinesPanel caseId={84} lines={[line]} currency="ZAR" canRestore showCustomer />);
    expect(screen.getByTestId('voided-line-723')).toHaveTextContent('Laptop · HiFi · 9 units');
    expect(screen.getByTestId('voided-line-723')).toHaveTextContent('Voided by Sam on 2026-12-28 20:00 UTC: Loaded twice.');
    await userEvent.click(screen.getByRole('button', { name: 'Restore line 723' }));
    await waitFor(() => expect(apiPost).toHaveBeenCalledWith('/api/v1/cpor/cases/84/lines/723/restore', {}));
  });

  it('asks for a reason before it voids', async () => {
    const onVoided = vi.fn();
    show(<VoidLineDialog caseId={84} line={line} onClose={vi.fn()} onVoided={onVoided} />);
    expect(screen.getByTestId('void-line-confirm')).toBeDisabled();
    await userEvent.type(screen.getByTestId('void-line-reason'), 'Loaded twice');
    await userEvent.click(screen.getByTestId('void-line-confirm'));
    await waitFor(() => expect(onVoided).toHaveBeenCalled());
    expect(apiPost).toHaveBeenCalledWith('/api/v1/cpor/cases/84/lines/723/void', { reason: 'Loaded twice' });
  });
});
