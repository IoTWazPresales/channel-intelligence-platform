import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { DashboardWidgetCard } from './DashboardWidgetCard';
import type { DashboardWidget, SemanticMetric } from './types';

vi.mock('@tanstack/react-query', () => ({
  useQuery: () => ({
    isLoading: false,
    isError: false,
    error: null,
    data: {
      ok: true,
      status: 'ok',
      value: 12,
      rows: null,
      series: null,
      message: null,
      data_vintage: { period_grain: 'week', bucket_min: '2026-01-05', bucket_max: '2026-03-29', formula: 'sellout_units' },
    },
  }),
}));

const widget: DashboardWidget = {
  id: 7,
  dashboard_id: 1,
  title: 'Sell-out',
  visual: 'kpi',
  metric_key: 'sellout_units',
  grains: ['period'],
  filters: {},
  period_grain: 'week',
  layout_json: null,
  saved_report_id: null,
  sort_order: 0,
};

const metric: SemanticMetric = {
  id: 'A3-05',
  key: 'sellout_units',
  label: 'Sell-out units',
  status: 'implemented',
  formula: 'Sum of distributor sell-out units, bucketed by week, month, or quarter',
  allowed_grains: [['period']],
};

describe('DashboardWidgetCard', () => {
  it('shows the KPI on a headline figure and keeps the definition behind About this figure', async () => {
    const user = userEvent.setup();
    render(<DashboardWidgetCard widget={widget} metric={metric} onEdit={() => undefined} onDelete={() => undefined} onPromote={() => undefined} />);
    expect(screen.getByTestId('dashboard-widget-value-7')).toHaveTextContent('12');
    expect(screen.getByText('Sell-out units')).toBeTruthy();
    const about = screen.getByRole('button', { name: 'About this figure' });
    expect(screen.queryByTestId('dashboard-widget-formula-7')).toBeNull();
    await user.hover(about);
    expect(await screen.findByTestId('dashboard-widget-formula-7')).toHaveTextContent('Sum of distributor sell-out units');
    expect(document.body.textContent ?? '').not.toContain('sellout_units');
  });

  it('one heading (board D1, D2): a generated title shows as the label, grain and range in the subtitle, no divider', () => {
    render(
      <DashboardWidgetCard
        widget={{ ...widget, title: 'Sell-out units (period by week)', visual: 'line' }}
        metric={metric}
        onEdit={() => undefined}
        onDelete={() => undefined}
        onPromote={() => undefined}
      />,
    );
    expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent(/^Sell-out units$/);
    expect(screen.getByTestId('dashboard-widget-subtitle-7')).toHaveTextContent('Weekly · All time');
    const header = screen.getByTestId('dashboard-widget-header-7');
    expect(getComputedStyle(header).borderBottomStyle === 'solid' && getComputedStyle(header).borderBottomWidth !== '0px').toBe(false);
  });

  it('edit tools (board D3) sit in the reveal group and stay keyboard reachable', () => {
    render(<DashboardWidgetCard widget={widget} metric={metric} onEdit={() => undefined} onDelete={() => undefined} onPromote={() => undefined} />);
    const tools = screen.getByTestId('dashboard-widget-tools-7');
    expect(tools).toHaveClass('widget-card-tools');
    expect(tools).toContainElement(screen.getByRole('button', { name: 'Edit Sell-out' }));
    expect(tools).toContainElement(screen.getByRole('button', { name: 'About this figure' }));
    for (const b of tools.querySelectorAll('button')) expect(b.getAttribute('tabindex')).not.toBe('-1');
  });

  it('a KPI is one surface with a sentence-case label (board D11)', () => {
    render(<DashboardWidgetCard widget={widget} metric={metric} onEdit={() => undefined} onDelete={() => undefined} onPromote={() => undefined} />);
    const label = screen.getByTestId('dashboard-widget-value-7-label');
    expect(getComputedStyle(label).textTransform).not.toBe('uppercase');
    expect(getComputedStyle(screen.getByTestId('dashboard-widget-value-7')).backgroundColor).toMatch(/^(transparent|rgba\(0, 0, 0, 0\)|)$/);
  });
});
