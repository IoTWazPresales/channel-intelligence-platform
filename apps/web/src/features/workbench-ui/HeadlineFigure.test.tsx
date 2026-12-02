import { screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { renderWithProviders } from '@/test-utils/renderWithProviders';

import { HeadlineFigure } from './HeadlineFigure';

describe('HeadlineFigure', () => {
  it('renders existing callers unchanged (label, value, unit, delta, caption)', () => {
    renderWithProviders(
      <HeadlineFigure label="Network cover" value="5.4" unit="weeks" delta={{ text: '0.6w', direction: 'down' }} caption="220 pairs" testId="t" />,
    );
    expect(screen.getByText('Network cover')).toBeInTheDocument();
    expect(screen.getByText('5.4')).toBeInTheDocument();
    expect(screen.getByText('weeks')).toBeInTheDocument();
    expect(screen.getByText('▼ 0.6w')).toBeInTheDocument();
    expect(screen.getByText('220 pairs')).toBeInTheDocument();
    expect(screen.getByTestId('t')).toHaveAttribute('data-state', 'ready');
    expect(screen.queryByTestId('sparkline')).toBeNull();
  });

  it('shows delta period, target and sparkline for the mockup tile', () => {
    renderWithProviders(
      <HeadlineFigure
        lead
        label="Network weeks of cover"
        value="5.4"
        unit="weeks"
        delta={{ text: '0.6w', direction: 'down', period: 'W38' }}
        target="target ≥ 4 weeks"
        sparkline={{ values: [6.3, 6.1, 5.4], label: '12-week trend, 6.3 to 5.4 weeks' }}
      />,
    );
    expect(screen.getByText('▼ 0.6w vs W38')).toBeInTheDocument();
    expect(screen.getByText('target ≥ 4 weeks')).toBeInTheDocument();
    expect(screen.getByRole('img', { name: '12-week trend, 6.3 to 5.4 weeks' })).toBeInTheDocument();
  });

  it('loading hides the value and marks the tile busy', () => {
    renderWithProviders(<HeadlineFigure label="Sell-out" value="15 560" state="loading" testId="t" />);
    expect(screen.queryByText('15 560')).toBeNull();
    expect(screen.getByTestId('t')).toHaveAttribute('aria-busy', 'true');
    expect(screen.getByText('Loading…')).toBeInTheDocument();
  });

  it('empty shows a dash and the reason in plain words', () => {
    renderWithProviders(<HeadlineFigure label="Fill vs plan" value="0.9" unit="%" state="empty" stateNote="No plan lines in P09." />);
    expect(screen.getByText('—')).toBeInTheDocument();
    expect(screen.queryByText('0.9')).toBeNull();
    expect(screen.getByText('No plan lines in P09.')).toBeInTheDocument();
  });

  it('stale keeps the value and says why in text, not colour only', () => {
    renderWithProviders(<HeadlineFigure label="Cover" value="5.4" state="stale" stateNote="Data as of 1 Aug 2026." />);
    expect(screen.getByText('5.4')).toBeInTheDocument();
    expect(screen.getByTestId('figure-stale-note')).toHaveTextContent('Data as of 1 Aug 2026.');
  });

  it('neutral delta is not coloured as good or bad', () => {
    renderWithProviders(<HeadlineFigure label="X" value="1" delta={{ text: '2', direction: 'up', goodWhen: 'neutral' }} />);
    expect(screen.getByText('▲ 2')).toBeInTheDocument();
  });

  it('is a size container only when it fits a box: a strip of figures must not collapse to nothing', () => {
    const rules = () => Array.from(document.querySelectorAll('style')).map((s) => s.textContent ?? '').join('\n');
    const { unmount } = renderWithProviders(<HeadlineFigure label="Strip tile" value="1" compact />);
    expect(rules()).not.toContain('container-type');
    unmount();
    renderWithProviders(<HeadlineFigure label="Widget tile" value="1" compact fitBox />);
    expect(rules()).toContain('container-type:size');
  });

  describe('target presentations', () => {
    const base = {
      label: 'Sell-through units',
      value: '24,860',
      unit: 'units',
      severity: 'bad' as const,
      statusLabel: 'Behind',
      target: 'Target ≥ 30,000 · 83% · 5,140 short',
      progress: { value: 0.829, label: '83% of target' },
      delta: { text: '12.3%', direction: 'up' as const, period: 'previous period' },
      sparkline: { values: [7200, 8100, 9560], label: 'Trend' },
    };

    it('tile: shows the status beside the delta, a progress rail and a trend, and no ring', () => {
      renderWithProviders(<HeadlineFigure {...base} presentation="tile" testId="t" />);
      expect(screen.getByTestId('t')).toHaveAttribute('data-presentation', 'tile');
      expect(screen.getByTestId('figure-status')).toHaveTextContent('Behind');
      expect(screen.getByText('↑ 12.3% vs previous period')).toBeInTheDocument();
      expect(screen.getByTestId('figure-target-progress')).toHaveAttribute('aria-valuenow', '83');
      expect(screen.getByTestId('sparkline')).toBeInTheDocument();
      expect(screen.queryByTestId('figure-target-ring')).toBeNull();
    });

    it('target: shows the attainment ring with its percentage, the period and a full-width trend', () => {
      renderWithProviders(<HeadlineFigure {...base} presentation="target" caption="1 Jul – 30 Sep" testId="t" />);
      expect(screen.getByTestId('t')).toHaveAttribute('data-presentation', 'target');
      expect(screen.getByTestId('figure-target-ring')).toHaveAccessibleName('83% of target');
      expect(screen.getByText('82.9%')).toBeInTheDocument();
      expect(screen.getByText('1 Jul – 30 Sep')).toBeInTheDocument();
      expect(screen.getByTestId('figure-status')).toHaveTextContent('Behind');
      expect(screen.queryByTestId('figure-target-progress')).toBeNull();
    });

    it('no ring is drawn when there is no attainment to show', () => {
      renderWithProviders(<HeadlineFigure {...base} progress={undefined} presentation="target" />);
      expect(screen.queryByTestId('figure-target-ring')).toBeNull();
    });

    it('keeps the standard tile for loading, empty and stale states', () => {
      renderWithProviders(<HeadlineFigure {...base} presentation="tile" state="empty" testId="t" />);
      expect(screen.getByTestId('t')).not.toHaveAttribute('data-presentation');
      expect(screen.queryByTestId('figure-status')).toBeNull();
    });

    it('a tile with no target still renders its value and unit', () => {
      renderWithProviders(<HeadlineFigure label="Orders" value="12" unit="orders" presentation="tile" testId="t" />);
      expect(screen.getByText('12')).toBeInTheDocument();
      expect(screen.queryByTestId('figure-status')).toBeNull();
      expect(screen.queryByTestId('figure-target-progress')).toBeNull();
    });
  });
});
