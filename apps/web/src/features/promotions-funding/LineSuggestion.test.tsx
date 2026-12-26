import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { LineSuggestion, priceHint, quantityHint } from './LineSuggestion';
import { lineIntelligence } from './lineSuggestion.fixture';

describe('LineSuggestion', () => {
  it('shows both quantities, the range and the evidence', () => {
    render(<LineSuggestion intel={lineIntelligence()} currency="ZAR" />);
    expect(screen.getByTestId('suggested-price')).toHaveTextContent('to');
    expect(screen.getByText(/Best tried, did not clear stock/)).toBeInTheDocument();
    expect(screen.getByTestId('expected-units')).toHaveTextContent('14939 to 313');
    expect(screen.getByTestId('stock-to-add')).toHaveTextContent('00 to 42');
    expect(screen.getByTestId('uplift-steps')).toHaveTextContent('every type');
    expect(screen.getByTestId('suggestion-flags')).toHaveTextContent('They do not stop a save');
  });

  it('says when a price was rounded, not rounded, or kept under one that failed', () => {
    const { rerender } = render(
      <LineSuggestion
        intel={lineIntelligence({ price: { rounding_note: 'Rounded down from 6,768: prices here usually end in 99', limit_note: 'Kept under 6,999, which did not clear stock here on C1' } })}
        currency="ZAR"
      />,
    );
    expect(screen.getByText(/Rounded down from 6,768/)).toBeInTheDocument();
    expect(screen.getByText(/Kept under 6,999/)).toBeInTheDocument();
    const reason = '6,499 did not clear stock. A lower price has not been tried.';
    const none = lineIntelligence({ price: { suggested: null, low: null, high: null, evidence: null, empty_reason: reason } });
    rerender(<LineSuggestion intel={none} currency="ZAR" />);
    expect(screen.getByTestId('suggested-price')).toHaveTextContent(reason);
    expect(priceHint(none)).toBe(reason);
  });

  it('gives plain reasons instead of numbers when there is no evidence', () => {
    const none = { value: null, low: null, high: null };
    const intel = lineIntelligence({
      price: { suggested: null, low: null, high: null, evidence: null, best_tried: null, tried: [], empty_reason: 'No price evidence' },
      quantity: { expected_units: none, stock_to_add: none, empty_reason: 'No weekly sell-through for this product at this customer' },
      flags: [],
    });
    render(<LineSuggestion intel={intel} currency="ZAR" />);
    expect(screen.getByTestId('suggested-price')).toHaveTextContent('No price evidence');
    expect(screen.getByTestId('suggested-quantity')).toHaveTextContent('No weekly sell-through');
    expect(screen.queryByTestId('suggestion-flags')).toBeNull();
    expect(priceHint(intel)).toBe('No price evidence');
    expect(quantityHint(intel)).toContain('No weekly sell-through');
  });

  it('keeps expected units when only stock is missing, and says a type has no automatic choice', () => {
    const intel = lineIntelligence({
      quantity: { basis: null, stock_to_add: { value: null, low: null, high: null }, stock_at_start: null, stock_empty_reason: 'No reported stock for this product at this customer' },
    });
    render(<LineSuggestion intel={intel} currency="ZAR" />);
    expect(screen.getByTestId('stock-to-add')).toHaveTextContent('No reported stock');
    expect(screen.getByText(/no automatic quantity/)).toBeInTheDocument();
    expect(quantityHint(intel)).toBe('Sells 149, add not known (39 to 313)');
  });
});
