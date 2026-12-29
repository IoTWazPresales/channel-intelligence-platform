import { ThemeProvider, createTheme } from '@mui/material/styles';
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { setMoneyFormat } from '@/features/settings/moneyFormat';
import { MoneyFormatScope, keepRequestsInFlight } from '@/features/settings/MoneyFormatBridge';
import { TILE_SLOW_TEXT } from '@/lib/tileQuery';

import { StockHealthPanel } from './StockHealthPanel';

const get = vi.hoisted(() => vi.fn());
vi.mock('@/lib/api', async (importOriginal) => ({ ...(await importOriginal<typeof import('@/lib/api')>()), apiGet: get }));

const timeout = () => new DOMException('signal timed out', 'TimeoutError');
const client = () => new QueryClient({ defaultOptions: { queries: { retryDelay: 20 } } });

function show(qc: QueryClient, ui = <StockHealthPanel />) {
  return render(
    <QueryClientProvider client={qc}>
      <ThemeProvider theme={createTheme()}>{ui}</ThemeProvider>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  get.mockReset();
  setMoneyFormat({ locale: null, primaryCurrency: null });
});

describe('a slow Stock health tile', () => {
  it('keeps loading, asks once more by itself, then says so plainly; Retry loads it', async () => {
    const calls = (part: string) => get.mock.calls.filter(([url]) => String(url).includes(part)).length;
    let fail = true;
    let secondTry: () => void = () => {};
    get.mockImplementation(async (url: string) => {
      if (url.includes('cover-distribution')) return { items: [], headlines: {} };
      if (fail && calls('aged_only') === 2) await new Promise<void>((r) => { secondTry = r; });
      if (fail) throw timeout();
      return { items: [], total: 0 };
    });
    show(client());
    const aged = screen.getByTestId('stock-health-aged');
    await waitFor(() => expect(calls('aged_only')).toBe(2));
    expect(aged).toHaveTextContent('Loading aged stock.');
    await act(async () => { secondTry(); });
    await waitFor(() => expect(aged).toHaveTextContent(TILE_SLOW_TEXT));
    expect(calls('aged_only')).toBe(2);
    expect(aged).not.toHaveTextContent(/Internal Server Error|signal timed out/);
    expect(screen.getByTestId('stock-health-replenishment')).toHaveTextContent('No distributor product is in breach.');
    fail = false;
    fireEvent.click(within(aged).getByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(aged).toHaveTextContent('No aged stock.'));
  });
});

describe('the page remount when the tenant format arrives', () => {
  function Tile() {
    const q = useQuery({ queryKey: ['tile'], queryFn: ({ signal }) => get('/tile', { signal }) });
    return <span data-testid="tile">{q.data ? String(q.data) : 'loading'}</span>;
  }

  it('joins the requests under way instead of sending them again', async () => {
    let answer: (v: string) => void = () => {};
    let signal: AbortSignal | undefined;
    get.mockImplementation((_url: string, opts: { signal: AbortSignal }) => {
      signal = opts.signal;
      return new Promise((resolve) => { answer = resolve; });
    });
    const qc = client();
    show(qc, <MoneyFormatScope><Tile /></MoneyFormatScope>);
    await waitFor(() => expect(get).toHaveBeenCalledTimes(1));
    act(() => {
      keepRequestsInFlight(qc);
      setMoneyFormat({ locale: 'de-DE', primaryCurrency: 'EUR' });
    });
    await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
    expect(get).toHaveBeenCalledTimes(1);
    expect(signal?.aborted).toBe(false);
    await act(async () => { answer('42'); });
    await waitFor(() => expect(screen.getByTestId('tile')).toHaveTextContent('42'));
    expect(qc.getQueryCache().find({ queryKey: ['tile'] })?.getObserversCount()).toBe(1);
  });
});
