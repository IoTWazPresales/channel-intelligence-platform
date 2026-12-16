import React from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { renderWithProviders } from '@/test-utils/renderWithProviders';

import AdminImportsPage from './page';

let searchString = '';

const shipmentTemplate = {
  id: 40,
  slug: 'inbound_shipments',
  display_name: 'Inbound shipments',
  description: 'Shipment evidence',
  requires_provider: true,
  accepted_file_types: ['.xlsx'],
  required_fields: ['order_no'],
  optional_fields: [] as string[],
  pipeline_ready: true,
  destructive_apply_requires_confirm: false,
};

function shipmentJob(id: number, overrides: Record<string, unknown> = {}) {
  return {
    id,
    status: 'completed',
    stage: 'shipment_mapping_ready',
    file_name: `ship-${id}.xlsx`,
    error_summary: null,
    template_slug: 'inbound_shipments',
    import_mode: 'validate',
    ...overrides,
  };
}

function mappingState(id: number, header: string) {
  return {
    id,
    stage: 'shipment_mapping_ready',
    status: 'completed',
    file_headers: [header],
    field_mapping: {},
    canonical_targets: ['order_no'],
    blocking_mapping_errors: [],
    mapping_valid: false,
    column_samples: { [header]: ['A-1'] },
    sheet_selection_confirmed: true,
    available_sheets: ['Sheet1'],
    selected_sheets: ['Sheet1'],
  };
}

const jobs: Record<number, ReturnType<typeof shipmentJob>> = {};
const maps: Record<number, ReturnType<typeof mappingState>> = {};

vi.mock('next/navigation', () => ({
  useSearchParams: () => new URLSearchParams(searchString),
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
  usePathname: () => '/admin/imports',
}));

vi.mock('@/features/data-stewardship/DataChrome', () => ({
  DataChrome: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));

vi.mock('@/features/data-stewardship/ImportCenterOverview', () => ({
  ImportCenterOverview: () => <div>Import Center</div>,
  ImportStartPanel: () => <div>Start an import</div>,
}));

vi.mock('@/features/data-stewardship/ImportJobCards', () => ({
  ImportJobCards: () => <div>job cards</div>,
}));

vi.mock('@/components/PageHeader', () => ({
  PageHeader: ({ title }: { title: string }) => <div>{title}</div>,
}));

vi.mock('@/components/ModuleDataSection', () => ({
  ModuleDataSection: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));

vi.mock('@/components/ModuleGridToolbar', () => ({
  ModuleGridToolbar: () => <div>toolbar</div>,
}));

vi.mock('@/components/EnterpriseDataGrid', () => ({
  EnterpriseDataGrid: () => <div>grid</div>,
}));

vi.mock('@/app/(app)/admin/shipment-evidence/ShipmentEntityStewardPanel', () => ({
  ShipmentEntityStewardPanel: () => <div data-testid="shipment-steward-stub" />,
}));

vi.mock('@/lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api')>();
  return {
    ...actual,
    apiGet: vi.fn(async (url: string) => {
      if (url === '/api/v1/auth/me') return [];
      if (url === '/api/v1/imports/templates') return [shipmentTemplate];
      if (url.startsWith('/api/v1/imports/jobs') && url.includes('limit=')) {
        return { items: [], total: 0, limit: 100, offset: 0, has_more: false };
      }
      if (url.startsWith('/api/v1/imports/sources')) {
        return [{ id: 9, code: 'acme', name: 'Acme feed', import_template_slug: 'inbound_shipments' }];
      }
      const mapping = url.match(/\/api\/v1\/imports\/jobs\/(\d+)\/shipment-mapping-state$/);
      if (mapping) return maps[Number(mapping[1])] ?? null;
      const progress = url.match(/\/api\/v1\/imports\/jobs\/(\d+)\/dsi-progress$/);
      if (progress) return { phase: 'complete', phase_label: 'Complete', status: 'complete', pct: 100 };
      const job = url.match(/\/api\/v1\/imports\/jobs\/(\d+)$/);
      if (job) return jobs[Number(job[1])] ?? null;
      if (url.includes('/mapping-candidates/tab-counts')) return null;
      return [];
    }),
    apiPost: vi.fn(async () => ({})),
    apiUrl: (path: string) => path,
    readFetchError: async () => 'error',
    safeDisplayError: () => 'error',
  };
});

vi.mock('@/lib/queryError', () => ({ toQueryError: () => null }));

function renderPage(client?: QueryClient) {
  const qc =
    client ??
    new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
  const user = userEvent.setup();
  renderWithProviders(
    <QueryClientProvider client={qc}>
      <AdminImportsPage />
    </QueryClientProvider>
  );
  return { user, qc };
}

async function reachShipmentUpload(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByText('Inbound shipments'));
  await user.click(await screen.findByLabelText(/Data provider \/ feed/i));
  await user.click(await screen.findByRole('option', { name: /Acme feed/i }));
  await user.click(await screen.findByRole('button', { name: /^Next$/i }));
  await user.click(await screen.findByRole('button', { name: /^Next$/i }));
  await screen.findByRole('button', { name: /Choose file/i });
}

describe('shipment import wizard job focus', () => {
  beforeEach(() => {
    searchString = '';
    jobs[801] = shipmentJob(801, { stage: 'loaded', status: 'completed', import_mode: 'apply' });
    jobs[802] = shipmentJob(802);
    maps[801] = mappingState(801, 'OldCol');
    maps[802] = mappingState(802, 'NewOrderCol');
    global.fetch = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ id: 802, status: 'completed', stage: 'shipment_mapping_ready', import_mode: 'validate' }),
    } as Response);
  });

  it('opens column mapping after upload when the URL has no job', async () => {
    const { user } = renderPage();
    await reachShipmentUpload(user);
    await user.upload(document.querySelector('input[type="file"]') as HTMLInputElement, new File(['x'], 'ship.xlsx'));
    expect(await screen.findByTestId('shipment-map-NewOrderCol')).toBeInTheDocument();
    expect(screen.queryByTestId('shipment-map-OldCol')).not.toBeInTheDocument();
  });

  it('focuses the uploaded job when an older shipment job is already open', async () => {
    searchString = 'job=801&source=9';
    jobs[801] = shipmentJob(801, { stage: 'validated', status: 'completed', import_mode: 'validate' });
    const { user } = renderPage();
    await screen.findByTestId('shipment-validate-finished');
    await user.click(screen.getByRole('button', { name: /^Back$/i }));
    await user.click(screen.getByRole('button', { name: /^Back$/i }));
    await screen.findByRole('button', { name: /Choose file/i });
    await user.upload(document.querySelector('input[type="file"]') as HTMLInputElement, new File(['x'], 'ship.xlsx'));
    expect(await screen.findByTestId('shipment-map-NewOrderCol')).toBeInTheDocument();
    expect(screen.queryByTestId('shipment-map-OldCol')).not.toBeInTheDocument();
  });

  it('shows a finished validation instead of Write evidence, and does not treat a missing review count as zero', async () => {
    searchString = 'job=801';
    jobs[801] = shipmentJob(801, { stage: 'validated', status: 'completed', import_mode: 'validate' });
    const { user } = renderPage();
    await waitFor(() => {
      expect(screen.getByTestId('shipment-validate-finished')).toHaveTextContent(
        'Checking which names still need review'
      );
    });
    expect(screen.queryByText('Write evidence')).not.toBeInTheDocument();
    expect(screen.queryByText(/Ready to apply/i)).not.toBeInTheDocument();
    expect(screen.getByTestId('shipment-steward-stub')).toBeInTheDocument();
    void user;
  });

  it('does not let a cached apply snapshot override a newer validated job', async () => {
    searchString = 'job=801';
    jobs[801] = shipmentJob(801, { stage: 'validated', status: 'completed', import_mode: 'validate' });
    const qc = new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    qc.setQueryData(['shipment-async-apply-import-job', 801], shipmentJob(801, {
      stage: 'loaded',
      status: 'completed',
      import_mode: 'apply',
    }));
    qc.setQueryData(['import-job', 801], jobs[801]);
    renderPage(qc);
    await waitFor(() => {
      expect(screen.getByTestId('shipment-validate-finished')).toHaveTextContent(
        'Checking which names still need review'
      );
    });
    expect(screen.queryByText('Write evidence')).not.toBeInTheDocument();
  });
});
