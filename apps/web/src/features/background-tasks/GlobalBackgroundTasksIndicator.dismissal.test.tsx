import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { renderWithProviders } from '@/test-utils/renderWithProviders';

import { useBackgroundTaskRegistry } from './backgroundTaskRegistry';
import { GlobalBackgroundTasksIndicator } from './GlobalBackgroundTasksIndicator';
import type { BackgroundTaskRecord } from './importJobProgress.types';

const menu = vi.hoisted(() => ({
  tasks: [] as BackgroundTaskRecord[],
}));

vi.mock('./fetchImportJobProgress', () => ({
  fetchBackgroundTasksList: vi.fn(async () => ({
    tasks: menu.tasks,
    count: menu.tasks.length,
    active_count: menu.tasks.filter((task) => task.status === 'running').length,
  })),
}));

vi.mock('./importJobTaskControl', () => ({
  cancelImportJob: vi.fn(),
  retryImportJob: vi.fn(),
}));

const dsiRunning: BackgroundTaskRecord = {
  task_id: 'dsi-run-12',
  import_job_id: 12,
  kind: 'dsi_pipeline',
  label: 'Distributor import 12',
  status: 'running',
  template_slug: 'distributor_inventory',
  phase_label: 'Processing rows',
};

describe('dismissed shipment result stays dismissed', () => {
  beforeEach(() => {
    useBackgroundTaskRegistry.setState({ clientTasks: {} });
    menu.tasks = [
      {
        task_id: 'shipment-done-801',
        import_job_id: 801,
        kind: 'shipment_import',
        label: 'Shipment import 801',
        status: 'succeeded',
        template_slug: 'inbound_shipments',
        phase_label: 'Review required',
        completed_at: '2026-12-16T10:00:00+00:00',
      },
      dsiRunning,
    ];
  });

  it('drops the validation notice and shows the later apply result', async () => {
    const user = userEvent.setup();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderWithProviders(
      <QueryClientProvider client={client}>
        <GlobalBackgroundTasksIndicator />
      </QueryClientProvider>
    );
    await user.click(await screen.findByRole('button', { name: 'Background tasks' }));
    await user.click(await screen.findByTestId('background-task-close-801'));
    await waitFor(() => {
      expect(screen.queryByText('Review required')).not.toBeInTheDocument();
    });
    expect(screen.getByTestId('background-task-dsi-run-12')).toBeInTheDocument();

    menu.tasks = [
      {
        task_id: 'shipment-done-801',
        import_job_id: 801,
        kind: 'shipment_import',
        label: 'Shipment import 801',
        status: 'succeeded',
        template_slug: 'inbound_shipments',
        phase_label: 'Applied',
        completed_at: '2026-12-16T11:00:00+00:00',
      },
      dsiRunning,
    ];
    await client.invalidateQueries({ queryKey: ['background-tasks-active'] });
    expect(await screen.findByText('Applied')).toBeInTheDocument();
    expect(screen.getByTestId('background-task-dsi-run-12')).toBeInTheDocument();
  });
});
