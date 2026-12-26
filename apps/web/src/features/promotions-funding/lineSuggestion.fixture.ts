import type { LineIntelligence } from './LineSuggestion';

/** Test data in the API's shape, from worked example A in docs/specs/PLANNER_INTELLIGENCE.md. */
export function lineIntelligence(over: { price?: object; quantity?: object; flags?: LineIntelligence['flags'] } = {}): LineIntelligence {
  return {
    version: 'planner-signals.v1',
    price: {
      suggested: 6768,
      low: 6153,
      high: 7472,
      currency: 'ZAR',
      tier: 'usual_discount',
      case_count: 1,
      regular_price: 7999,
      evidence: 'Regular price less 15%, the middle discount of 40 past prices at this customer',
      empty_reason: null,
      best_tried: { price: 6499, case_code: 'C1', note: 'Best tried, did not clear stock' },
      tried: [
        { case_id: 1, case_code: 'C1', price: 6499, from: '2026-01-08', to: '2026-01-23', uplift: 0.88, outcome: 'too_slow', several_prices: false },
      ],
      ...over.price,
    },
    quantity: {
      basis: 'expected_units',
      expected_units: { value: 149, low: 39, high: 313 },
      run_rate_only_units: 114,
      stock_to_add: { value: 0, low: 0, high: 42 },
      stock_at_start: 670,
      target_stock: 398,
      target_cover_weeks: 4,
      target_cover_source: 'tenant_default',
      net_gain_units: 35,
      run_rate: { weekly: 99.6, weeks_used: 8, weeks_out_of_stock: 0, weeks_in_promotion: 0, as_of: '2026-03-23' },
      uplift: {
        value: 1.31,
        low: 0.35,
        high: 2.75,
        results: 140,
        reason: null,
        steps: [
          { group: 'all', label: 'All past promotions, every type', results: 140, cases: 68, median: 1.09, most_effect: false },
          { group: 'customer_type', label: 'Same customer and type', results: 39, cases: 15, median: 1.57, most_effect: true },
        ],
      },
      empty_reason: null,
      stock_empty_reason: null,
      ...over.quantity,
    },
    signals: [],
    flags: over.flags ?? [
      { key: 'will_not_clear', severity: 'warning', text: 'About 521 units would be left. The target is 398', blocks: false },
    ],
  };
}
