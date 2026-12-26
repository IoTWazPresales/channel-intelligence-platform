import { describe, expect, it } from 'vitest';

import { budgetUse, reservationText, skuGapsHref, type ReservationCoverage } from './reservation';

const coverage = (over: Partial<ReservationCoverage> = {}): ReservationCoverage => ({
  status: 'partial',
  items_total: 177,
  items_used: 38,
  units_total: 1,
  units_used: 1,
  skipped: [],
  ...over,
});

describe('planned reservation wording', () => {
  it('says where the distributor came from', () => {
    const text = reservationText(
      'ok',
      coverage({ distributor_sources: { lineup: 1, shipped_product: 140, shipped_customer: 36 } }),
      '2026Q2',
    );
    expect(text).toBe(
      'Covers all 177 line-up items for 2026Q2. Distributor taken from the line-up for 1, shipments of the product for 140, shipments to the customer in the last 12 months for 36.',
    );
    expect(reservationText('ok', coverage(), '2026Q2')).toBe('Covers all 177 line-up items for 2026Q2.');
  });

  it('names distributors whose margins differ, with each margin', () => {
    const text = reservationText(
      'partial',
      coverage({
        skipped: [{ reason: 'distributor_margins_differ', items: 47, units: 3 }],
        differing_distributors: [
          { items: 47, distributors: [{ id: 1, name: 'One', margin_pct: 0.07 }, { id: 2, name: 'Two', margin_pct: 0.055 }] },
        ],
      }),
      '2026Q2',
    );
    expect(text).toContain('47 have distributors with different margins.');
    expect(text).toContain('Different margins for 47: One 7%, Two 5.5%.');
  });

  it('counts the items that only need a SKU assumption', () => {
    const data = { reservation_status: 'partial' as const, reservation_coverage: coverage({ skipped: [{ reason: 'missing_sku_assumption', items: 139, units: 1 }] }) };
    expect(budgetUse(data, '2026Q2').missingSku).toBe(139);
    expect(budgetUse(undefined, '2026Q2').missingSku).toBe(0);
    expect(skuGapsHref('2026Q2')).toBe('/costs?quarter=2026Q2');
  });
});
