import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { renderWithProviders } from '@/test-utils/renderWithProviders';

import { useBackgroundTaskRegistry } from './backgroundTaskRegistry';
import { GlobalBackgroundTasksIndicator } from './GlobalBackgroundTasksIndicator';

vi.mock('./fetchImportJobProgress', () => ({
  fetchBackgroundTasksList: vi.fn(async () => ({
    tasks: [
      {
        task_id: 'shipment-done-801',
        import_job_id: 801,
        kind: 'shipment_import',
        label: 'Shipment import 801',
        status: 'succeeded',
        template_slug: 'inbound_shipments',
        phase_label: 'Review required',
      },
      {
        task_id: 'dsi-run-12',
        import_job_id: 12,
        kind: 'dsi_pipeline',
        label: 'Distributor import 12',
        status: 'running',
        template_slug: 'distributor_inventory',
        phase_label: 'Processing rows',
        pct: 10,
        current_row: 1,
        total_rows: 10,
      },
    ],
    count: 2,
    active_count: 1,
  })),
}));

vi.mock('./importJobTaskControl', () => ({
  cancelImportJob: vi.fn(),
  retryImportJob: vi.fn(),
}));

describe('background task menu', () => {
  beforeEach(() => {
    useBackgroundTaskRegistry.setState({ clientTasks: {} });
  });

  it('opens the finished shipment and keeps distributor inventory on its own page', async () => {
    useBackgroundTaskRegistry.getState().registerTask({
      taskId: 'shipment-validate-client-801',
      importJobId: 801,
      kind: 'shipment_import',
      label: 'Validating shipment import 801',
    });
    const user = userEvent.setup();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderWithProviders(
      <QueryClientProvider client={client}>
        <GlobalBackgroundTasksIndicator />
      </QueryClientProvider>
    );
    await user.click(await screen.findByRole('button', { name: 'Background tasks' }));
    const shipment = await screen.findByTestId('background-task-shipment-done-801');
    expect(shipment).toHaveAttribute('href', '/admin/imports?job=801');
    expect(shipment).toHaveTextContent('Review required');
    expect(screen.queryByText('Queued')).not.toBeInTheDocument();
    expect(screen.getByTestId('background-task-dsi-run-12')).toHaveAttribute(
      'href',
      '/admin/mappings?import_job_id=12'
    );
  });
});
