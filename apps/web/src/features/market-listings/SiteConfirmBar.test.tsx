import type { ReactNode } from 'react';
import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { SiteConfirmBar } from './SiteConfirmBar';

const queue = {
  data: { items: [] as { id: number }[], no_longer_qualifies: [] as { id: number }[] },
  isPending: false,
  isError: false,
};

vi.mock('./discoveryApi', () => ({
  useSiteCandidates: () => queue,
}));

vi.mock('next/link', () => ({
  default: ({ href, children }: { href: string; children: ReactNode }) => <a href={href}>{children}</a>,
}));

describe('SiteConfirmBar', () => {
  beforeEach(() => {
    queue.data = { items: [], no_longer_qualifies: [] };
    queue.isPending = false;
    queue.isError = false;
  });

  it('renders nothing when there is nothing to review', () => {
    const { container } = render(<SiteConfirmBar />);
    expect(container).toBeEmptyDOMElement();
  });

  it('links to the review section and has no buttons', () => {
    queue.data = { items: [{ id: 7 }, { id: 8 }], no_longer_qualifies: [] };
    render(<SiteConfirmBar />);
    const link = screen.getByRole('link', { name: '2 sites waiting for review → Review' });
    expect(link).toHaveAttribute('href', '/listing-capture?tab=discovery#discover-section-queue');
    expect(screen.queryByRole('button')).toBeNull();
  });
});
