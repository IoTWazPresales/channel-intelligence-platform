import { ThemeProvider, createTheme } from '@mui/material/styles';
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { StartWorkPanel } from './StartWorkPanel';
import { startVerbsForRole } from './startWork';

vi.mock('@/features/shell/useCurrentUser', () => ({
  useCurrentUser: () => ({ data: { id: 'u1', role: 'admin' } }),
}));

describe('StartWorkPanel', () => {
  it('renders start jobs as action cards, not blotter rows or import-center tiles', () => {
    render(
      <ThemeProvider theme={createTheme()}>
        <StartWorkPanel />
      </ThemeProvider>
    );
    expect(screen.getByTestId('start-work')).toBeInTheDocument();
    expect(screen.getByTestId('start-work-cards')).toBeInTheDocument();
    expect(screen.getByText('Start work')).toBeInTheDocument();
    expect(screen.getByTestId('start-work-create-lineup')).toHaveTextContent('Import a lineup');
    expect(screen.getByRole('link', { name: /Import a lineup/i })).toHaveAttribute('href', '/admin/imports?unified=1');
    const jobs = startVerbsForRole('admin');
    expect(jobs.length).toBeGreaterThanOrEqual(7);
    const compact = screen.getAllByRole('link').filter((el) => el.getAttribute('data-variant') === 'compact');
    expect(compact).toHaveLength(jobs.length);
    for (const job of jobs) {
      const link = compact.find((el) => el.getAttribute('href') === job.href);
      expect(link, job.id).toBeTruthy();
      expect(link).toHaveTextContent(job.label);
    }
    expect(screen.queryByText('distributor_inventory')).not.toBeInTheDocument();
  });
});
