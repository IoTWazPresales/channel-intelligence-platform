import { describe, expect, it } from 'vitest';

import { formatMatrixCell, type MatrixCell } from './competitionMatrix';

const cell: MatrixCell = {
  product_id: 7,
  host: 'shop.example.test',
  our_price: 1400,
  our_currency: 'USD',
  competitors: [
    {
      name: 'Other notebook',
      price: 1499,
      currency: 'USD',
      on_promo: true,
      observed_at: '2026-12-18T12:00:00+00:00',
    },
  ],
};

describe('formatMatrixCell', () => {
  it('shows our shelf price and their stored price, promo, and date', () => {
    const text = formatMatrixCell(cell);
    expect(text).toContain('Ours 1400 USD');
    expect(text).toContain('Other notebook · 1499 USD · promo · 2026-12-18');
  });

  it('leaves an empty cell blank', () => {
    expect(formatMatrixCell(undefined)).toBe('');
  });
});
