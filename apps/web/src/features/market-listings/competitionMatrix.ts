/** Display text for one competition-matrix cell. No price arithmetic. */

export type MatrixCompetitor = {
  name: string;
  sku?: string | null;
  price: number | null;
  currency: string | null;
  on_promo: boolean | null;
  observed_at: string | null;
};

export type MatrixCell = {
  product_id: number;
  host: string;
  our_price: number | null;
  our_currency: string | null;
  competitors: MatrixCompetitor[];
};

function money(price: number | null, currency: string | null): string {
  if (price == null || Number.isNaN(price)) return '—';
  const amount = Number.isInteger(price) ? String(price) : price.toFixed(2);
  return currency ? `${amount} ${currency}` : amount;
}

function day(value: string | null): string {
  return value ? value.slice(0, 10) : '';
}

export function formatMatrixCell(cell: MatrixCell | undefined): string {
  if (!cell) return '';
  const ours = `Ours ${money(cell.our_price, cell.our_currency)}`;
  const theirs = cell.competitors.map((row) => {
    const promo = row.on_promo ? 'promo' : '';
    return [row.name, money(row.price, row.currency), promo, day(row.observed_at)].filter(Boolean).join(' · ');
  });
  return [ours, ...theirs].join('\n');
}
