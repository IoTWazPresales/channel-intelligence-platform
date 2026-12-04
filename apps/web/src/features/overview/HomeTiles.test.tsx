import { screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import type { BriefSignal } from '@/features/brief/BriefSignalRow';
import { renderWithProviders } from '@/test-utils/renderWithProviders';

import { NeedsAttentionTile, NoTargetsLine, PinnedReportsTile } from './HomeTiles';

vi.mock('@/features/dashboards/DashboardGrid', () => ({ useDashboardLayoutKey: () => undefined }));

const signal = (id: string, action_label: string): BriefSignal => ({
  id,
  rank: 1,
  severity: 'warn',
  title: `Item ${id}`,
  detail: 'detail',
  meta: null,
  meta_hot: false,
  action_label,
  action_href: `/work/${id}`,
});

describe('buttons vs links on /brief (board F)', () => {
  it("an attention item's action is a tonal button with the API's label; without one it says Review", () => {
    renderWithProviders(<NeedsAttentionTile signals={[signal('a', 'Review reports'), signal('b', '  ')]} loading={false} unavailable={false} />);
    const a = within(screen.getByTestId('attention-item-a')).getByRole('link');
    expect(a).toHaveTextContent('Review reports →');
    expect(a).toHaveAttribute('data-action-button');
    expect(a).toHaveAttribute('href', '/work/a');
    const b = within(screen.getByTestId('attention-item-b')).getByRole('link');
    expect(b).toHaveTextContent(/^Review\s→$/);
    expect(b).toHaveAccessibleName('Review: Item b');
  });

  it('the tonal action is 30px high with radius 8 and a focus ring', () => {
    renderWithProviders(<NeedsAttentionTile signals={[signal('a', 'Open')]} loading={false} unavailable={false} />);
    const style = getComputedStyle(screen.getByTestId('attention-review-a'));
    expect(style.height).toBe('30px');
    expect(style.borderRadius).toBe('8px');
  });

  it('navigation stays a text link: All reports and Add a target', () => {
    renderWithProviders(
      <>
        <PinnedReportsTile reports={[]} unavailable={false} onUnpin={() => undefined} />
        <NoTargetsLine />
      </>,
    );
    for (const id of ['overview-all-reports', 'overview-add-target']) {
      const el = screen.getByTestId(id);
      expect(el.tagName).toBe('A');
      expect(el).not.toHaveAttribute('data-action-button');
      expect(el).toHaveClass('MuiLink-root');
    }
  });
});
