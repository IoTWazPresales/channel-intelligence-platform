import { screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { renderWithProviders } from '@/test-utils/renderWithProviders';

import { MergePreviewNotices, mergeBlocked, type MergePreviewBlock } from './MergePreviewNotices';

const blocked: MergePreviewBlock = {
  blocked: true,
  loser_plans: [
    {
      customer_id: 2,
      customer_name: 'Kappa Commercial',
      fk_breakdown: [{ label: 'Sell-out', count: 3 }],
      key_collisions: [
        {
          table: 'fact_customer_sales',
          column: 'customer_id',
          unique_key: 'uq_example',
          rows: 2,
          reason: '2 row(s) in fact_customer_sales already exist for the keeper with the same product_id.',
        },
      ],
    },
  ],
};

const derived: MergePreviewBlock = {
  blocked: false,
  loser_plans: [
    {
      customer_id: 2,
      customer_name: 'Kappa Commercial',
      fk_breakdown: [],
      derived_replaced: [
        { table: 'fact_demand_forecast', rows: 4, reason: 'recomputed' },
        { table: 'fact_customer_velocity', rows: 1, reason: 'recomputed' },
      ],
    },
  ],
};

describe('MergePreviewNotices', () => {
  it('renders nothing when there is no preview', () => {
    renderWithProviders(<MergePreviewNotices preview={null} />);
    expect(screen.queryByTestId('merge-blocked')).not.toBeInTheDocument();
    expect(screen.queryByTestId('merge-derived')).not.toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('shows the blocked collision reason with the customer name', () => {
    renderWithProviders(<MergePreviewNotices preview={blocked} />);
    expect(screen.getByTestId('merge-blocked')).toHaveTextContent('Kappa Commercial');
    expect(screen.getByTestId('merge-blocked')).toHaveTextContent(
      '2 row(s) in fact_customer_sales already exist for the keeper with the same product_id.'
    );
  });

  it('shows how many derived rows are replaced', () => {
    renderWithProviders(<MergePreviewNotices preview={derived} />);
    expect(screen.getByTestId('merge-derived')).toHaveTextContent('5 forecast and velocity rows');
    expect(screen.queryByTestId('merge-blocked')).not.toBeInTheDocument();
  });

  it('treats only an explicit blocked preview as blocked', () => {
    expect(mergeBlocked(null)).toBe(false);
    expect(mergeBlocked(undefined)).toBe(false);
    expect(mergeBlocked({})).toBe(false);
    expect(mergeBlocked({ blocked: false })).toBe(false);
    expect(mergeBlocked(blocked)).toBe(true);
  });
});
