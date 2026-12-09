import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { renderWithProviders } from '@/test-utils/renderWithProviders';

import { CstBulkUploadDialog } from './CstBulkUploadDialog';

vi.mock('@/lib/api', () => ({
  apiGet: vi.fn(),
  apiPatch: vi.fn(),
  apiPost: vi.fn(),
  apiPostFormData: vi.fn(),
  safeDisplayError: (e: unknown) => (e instanceof Error ? e.message : String(e)),
}));

import { apiGet, apiPatch, apiPost, apiPostFormData } from '@/lib/api';

const apiGetMock = vi.mocked(apiGet);
const apiPatchMock = vi.mocked(apiPatch);
const apiPostMock = vi.mocked(apiPostFormData);

const CUSTOMERS = [
  { id: 20, name: 'Takealot', layout_count: 2 },
  { id: 299, name: 'AMAZON COMMERCIAL SERVICES (SOUTH AFRICA)', layout_count: 0 },
  { id: 55, name: 'One-off customer' },
];
const LEGACY_LABEL = 'Product, any identifier (older layouts)';
const TARGETS = [
  { value: 'raw_sales_model_token', label: 'Sales model / marketing name', group: 'main' },
  { value: 'raw_part_number_token', label: 'Part number', group: 'main' },
  { value: 'raw_barcode_token', label: 'Barcode (EAN or UPC)', group: 'main' },
  { value: 'raw_article_token', label: 'Customer product code', group: 'main' },
  { value: 'units_sold', label: 'Units sold', group: 'main' },
  { value: 'reported_soh', label: 'On-hand (stock)', group: 'main' },
  { value: 'unit_mac', label: 'Unit MAC', group: 'more' },
  { value: 'raw_product_token', label: LEGACY_LABEL, group: 'more', legacy: true },
];
const LAYOUT = {
  id: 7,
  customer_id: 20,
  name: 'Weekly report',
  headers: ['barcode', 'sales'],
  report_structure_type: 'flat',
  is_hidden: false,
};

function file(name = 'week 1.csv') {
  return new File(['x'], name, { type: 'text/csv' });
}

function renderDialog(onJobsCreated = vi.fn(), onClose = vi.fn()) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return {
    user: userEvent.setup(),
    onJobsCreated,
    onClose,
    ...renderWithProviders(
      <QueryClientProvider client={qc}>
        <CstBulkUploadDialog open onClose={onClose} onJobsCreated={onJobsCreated} />
      </QueryClientProvider>,
    ),
  };
}

async function pickCustomer(user: ReturnType<typeof userEvent.setup>, name: string) {
  await user.click(screen.getByRole('combobox', { name: 'Customer' }));
  await user.click(await screen.findByRole('option', { name }));
}

describe('CstBulkUploadDialog', () => {
  beforeEach(() => {
    apiGetMock.mockReset();
    apiPatchMock.mockReset();
    apiPostMock.mockReset();
    vi.mocked(apiPost).mockReset();
    apiGetMock.mockImplementation(async (path: string) => {
      if (path.startsWith('/api/v1/imports/cst/upload-customers')) return CUSTOMERS;
      if (path.startsWith('/api/v1/imports/cst/layouts')) return [LAYOUT];
      // The worker has already read the job: the first poll finds it finished.
      if (/\/api\/v1\/imports\/jobs\/\d+\/dsi-progress$/.test(path)) return { phase: 'complete', status: 'complete' };
      const job = /\/api\/v1\/imports\/jobs\/(\d+)$/.exec(path);
      if (job) return { id: Number(job[1]), status: 'completed', stage: 'loaded', error_summary: null };
      throw new Error(`unexpected GET ${path}`);
    });
  });

  it('includes one-off customers in the named customer picker', async () => {
    const { user } = renderDialog();
    await user.click(await screen.findByRole('combobox', { name: 'Customer' }));
    expect(await screen.findByRole('option', { name: 'Takealot' })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'AMAZON COMMERCIAL SERVICES (SOUTH AFRICA)' })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'One-off customer' })).toBeInTheDocument();
    expect(screen.queryByText(/source/i)).toBeNull();
    expect(apiGetMock.mock.calls.map((c) => c[0])).not.toContain('/api/v1/imports/sources');
  });

  it('uploads once and chooses the worksheet before column mapping and stewardship', async () => {
    apiGetMock.mockImplementation(async (path: string) => {
      if (path.endsWith('/upload-customers')) return CUSTOMERS;
      if (path.endsWith('/jobs/72')) return {
        id: 72, status: 'completed', stage: 'schema_inferred',
        staged_metadata: { cst_group_intake: { sheets: ['Summary', 'Detail'] } },
      };
      if (path.endsWith('/cst-group-columns?sheet=Detail')) return {
        sheet: 'Detail', header_row: 2, columns: ['Chain', 'Barcode', 'Units', 'Date'],
        samples: { Chain: ['A'], Barcode: ['1234567890123'] }, customer_column: 'Chain',
        field_mapping: { Barcode: 'raw_barcode_token', Units: 'units_sold', Date: 'raw_period_ref' },
        targets: [...TARGETS, { value: 'raw_period_ref', label: 'Period', group: 'main' }],
      };
      throw new Error(`unexpected GET ${path}`);
    });
    apiPostMock.mockResolvedValueOnce({
      group_count: 1,
      jobs: [{ outcome: 'created', import_job_id: 72, status: 'running', filenames: ['Group.xlsx'] }],
    });
    vi.mocked(apiPost).mockResolvedValueOnce({ status: 'running' });
    const { user, container, onJobsCreated } = renderDialog();
    await user.click(screen.getByRole('combobox', { name: 'Assign customers' }));
    await user.click(await screen.findByRole('option', { name: 'Customers from file' }));
    await user.type(screen.getByRole('textbox', { name: 'Report feed name' }), 'Weekly group');
    await user.upload(container.ownerDocument.querySelector('input[type="file"]')!, file('Group.xlsx'));
    await user.click(screen.getByRole('button', { name: 'Upload workbook' }));
    const worksheet = await screen.findByRole('combobox', { name: /Worksheet/ });
    expect(screen.getByRole('button', { name: 'Check column layouts' })).toBeDisabled();
    expect(onJobsCreated).not.toHaveBeenCalled();
    await user.click(worksheet);
    await user.click(await screen.findByRole('option', { name: 'Detail' }));
    await user.click(screen.getByRole('button', { name: 'Check column layouts' }));
    expect(await screen.findByTestId('cst-group-columns-map-Barcode')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Validate file' }));
    await waitFor(() => expect(onJobsCreated).toHaveBeenCalledWith([72]));
    expect(apiPostMock).toHaveBeenCalledTimes(1);
    expect(apiPostMock.mock.calls[0]?.[0]).toBe('/api/v1/imports/cst/batch-jobs');
    const form = apiPostMock.mock.calls[0]?.[1] as FormData;
    expect(form.get('customer_id')).toBeNull();
    expect(JSON.parse(String(form.get('group')))).toEqual({ feed_name: 'Weekly group' });
    expect(apiPost).toHaveBeenCalledWith('/api/v1/imports/jobs/72/cst-group-review', {
      sheet: 'Detail', header_row: 2, customer_column: 'Chain', report_week: null,
      field_mapping: { Barcode: 'raw_barcode_token', Units: 'units_sold', Date: 'raw_period_ref' },
    });
  });

  it('shows the customer\'s saved layouts and renames one', async () => {
    apiPatchMock.mockResolvedValue({ ...LAYOUT, name: 'Takealot weekly' });
    const { user } = renderDialog();
    await pickCustomer(user, 'Takealot');
    const saved = await screen.findByTestId('cst-saved-layouts');
    expect(within(saved).getByText('Weekly report')).toBeInTheDocument();
    await user.click(within(saved).getByRole('button', { name: 'Rename' }));
    const input = within(saved).getByLabelText('Name of layout Weekly report');
    await user.clear(input);
    await user.type(input, 'Takealot weekly');
    await user.click(within(saved).getByRole('button', { name: 'Save name' }));
    await waitFor(() =>
      expect(apiPatchMock).toHaveBeenCalledWith('/api/v1/imports/cst/layouts/7', { name: 'Takealot weekly' }),
    );
  });

  it('a file that matches a saved layout needs no mapping and uploads for the customer', async () => {
    apiPostMock.mockImplementation(async (path: string) => {
      if (path.endsWith('/batch-propose')) {
        return {
          group_count: 1,
          file_count: 1,
          customer_id: 20,
          targets: TARGETS,
          files: [
            {
              filename: 'week 1.csv',
              readable: true,
              columns: ['Barcode', 'sales'],
              layout_signature: 'sig1',
              layout: { id: 7, name: 'Weekly report' },
              detected_mapping: {},
              samples: {},
            },
          ],
        };
      }
      return { group_count: 1, jobs: [{ outcome: 'created', import_job_id: 55, filenames: ['week 1.csv'] }] };
    });
    const { user, onJobsCreated, onClose } = renderDialog();
    await pickCustomer(user, 'Takealot');
    await user.upload(document.querySelector('input[type="file"]') as HTMLInputElement, file());
    await user.click(screen.getByTestId('cst-bulk-preview-groups'));
    expect(await screen.findByText(/Every file matches a saved layout/)).toBeInTheDocument();
    expect(screen.getByText('Layout: Weekly report')).toBeInTheDocument();
    await user.click(screen.getByTestId('cst-bulk-upload-submit'));

    await waitFor(() => expect(onJobsCreated).toHaveBeenCalledWith([55]));
    expect(onClose).toHaveBeenCalled();
    const [, fd] = apiPostMock.mock.calls[1];
    expect((fd as FormData).get('customer_id')).toBe('20');
    expect((fd as FormData).has('source_id')).toBe(false);
    expect((fd as FormData).has('layouts')).toBe(false);
    // The wizard's import mode goes with the upload (validate unless the wizard says apply).
    expect((fd as FormData).get('import_mode')).toBe('validate');
  });

  it('an unrecognised layout opens the mapping step, blocks upload until the product is mapped, then saves it', async () => {
    apiPostMock.mockImplementation(async (path: string) => {
      if (path.endsWith('/batch-propose')) {
        return {
          group_count: 1,
          file_count: 1,
          customer_id: 299,
          targets: TARGETS,
          files: [
            {
              filename: 'amazon w1.csv',
              readable: true,
              columns: ['Artikel Nr', 'Stuks'],
              layout_signature: 'sigNEW',
              layout: null,
              similar_layout: null,
              detected_mapping: { Stuks: 'units_sold' },
              samples: { 'Artikel Nr': ['A1'], Stuks: ['3'] },
            },
          ],
        };
      }
      return { group_count: 1, jobs: [{ outcome: 'created', import_job_id: 56, filenames: ['amazon w1.csv'] }] };
    });
    const { user, onJobsCreated } = renderDialog();
    await pickCustomer(user, 'AMAZON COMMERCIAL SERVICES (SOUTH AFRICA)');
    await user.upload(document.querySelector('input[type="file"]') as HTMLInputElement, file('amazon w1.csv'));
    await user.click(screen.getByTestId('cst-bulk-preview-groups'));

    const card = await screen.findByTestId('cst-new-layout-sigNEW');
    expect(within(card).getByText(/New column layout/)).toBeInTheDocument();
    expect(screen.getByText('New layout: map the columns')).toBeInTheDocument();
    // Units are detected; the product column is not mapped yet, so the upload is blocked.
    expect(screen.getByTestId('cst-bulk-upload-submit')).toBeDisabled();

    // Open the first row's list (Artikel Nr) with its popup button: it shows every target.
    await user.click(within(card).getAllByRole('button', { name: 'Open' })[0]);
    // The dropdown is portalled outside the dialog, so the dialog marks it hidden to role queries.
    // It offers the separate identifier columns and a "More columns" group, but not the older single column.
    expect(await screen.findByRole('option', { name: /^Part number/, hidden: true })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: /^Sales model \/ marketing name/, hidden: true })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: /^Customer product code/, hidden: true })).toBeInTheDocument();
    expect(screen.getByText('More columns')).toBeInTheDocument();
    expect(screen.getByRole('option', { name: /^Unit MAC/, hidden: true })).toBeInTheDocument();
    expect(screen.queryByRole('option', { name: LEGACY_LABEL, hidden: true })).toBeNull();
    await user.click(screen.getByRole('option', { name: /^Barcode \(EAN or UPC\)/, hidden: true }));
    await waitFor(() => expect(screen.getByTestId('cst-bulk-upload-submit')).toBeEnabled());

    await user.click(screen.getByTestId('cst-bulk-upload-submit'));
    await waitFor(() => expect(onJobsCreated).toHaveBeenCalledWith([56]));
    const fd = apiPostMock.mock.calls[1][1] as FormData;
    expect(fd.get('customer_id')).toBe('299');
    expect(JSON.parse(String(fd.get('layouts')))).toEqual([
      {
        signature: 'sigNEW',
        name: 'amazon w1 layout',
        field_mapping: { Stuks: 'units_sold', 'Artikel Nr': 'raw_barcode_token' },
      },
    ]);
  });

  it('a column with no value in the rows read says so, with the number of rows read', async () => {
    apiPostMock.mockImplementation(async (path: string) => {
      if (path.endsWith('/batch-propose')) {
        return {
          group_count: 1,
          file_count: 2,
          customer_id: 299,
          targets: TARGETS,
          files: [
            {
              index: 0,
              filename: 'makro w1.xlsx',
              readable: true,
              columns: ['Artikel Nr', 'Stuks', 'Promo'],
              layout_signature: 'sigBIG',
              layout: null,
              detected_mapping: {},
              samples: { 'Artikel Nr': ['A1'], Stuks: ['3'], Promo: [] },
              sample_rows_scanned: 50000,
              samples_whole_file: false,
              empty_sample_columns: ['Promo'],
            },
            {
              index: 1,
              filename: 'game w1.csv',
              readable: true,
              columns: ['SKU', 'Units', 'Notes'],
              layout_signature: 'sigSMALL',
              layout: null,
              detected_mapping: {},
              samples: { SKU: ['G1'], Units: ['1'], Notes: [] },
              sample_rows_scanned: 12,
              samples_whole_file: true,
              empty_sample_columns: ['Notes'],
            },
          ],
        };
      }
      throw new Error(`unexpected POST ${path}`);
    });
    const { user } = renderDialog();
    await pickCustomer(user, 'AMAZON COMMERCIAL SERVICES (SOUTH AFRICA)');
    await user.upload(document.querySelector('input[type="file"]') as HTMLInputElement, [
      file('makro w1.xlsx'),
      file('game w1.csv'),
    ]);
    await user.click(screen.getByTestId('cst-bulk-preview-groups'));

    const big = await screen.findByTestId('cst-new-layout-sigBIG');
    expect(within(big).getByText('No values found in the first 50,000 rows.')).toBeInTheDocument();
    expect(within(big).getAllByText(/No values/)).toHaveLength(1);
    const small = screen.getByTestId('cst-new-layout-sigSMALL');
    expect(within(small).getByText('No values in this file.')).toBeInTheDocument();
    // Each file row shows its own preview, by position.
    const list = screen.getByTestId('cst-bulk-file-list');
    expect(within(list).getAllByText('New layout: map the columns')).toHaveLength(2);
  });

  it('a layout that maps the older single product column keeps loading and is offered a re-map into the new slots', async () => {
    apiPostMock.mockImplementation(async (path: string) => {
      if (path.endsWith('/batch-propose')) {
        return {
          group_count: 1,
          file_count: 1,
          customer_id: 20,
          targets: TARGETS,
          files: [
            {
              filename: 'week 1.csv',
              readable: true,
              columns: ['Artikel Nr', 'Stuks'],
              layout_signature: 'sigOLD',
              layout: {
                id: 7,
                name: 'Weekly report',
                legacy_product_slot: true,
                mapping: { 'Artikel Nr': 'raw_product_token', Stuks: 'units_sold' },
              },
              detected_mapping: {},
              samples: { 'Artikel Nr': ['A1'], Stuks: ['3'] },
            },
          ],
        };
      }
      return { group_count: 1, jobs: [{ outcome: 'created', import_job_id: 57, filenames: ['week 1.csv'] }] };
    });
    const { user, onJobsCreated } = renderDialog();
    await pickCustomer(user, 'Takealot');
    await user.upload(document.querySelector('input[type="file"]') as HTMLInputElement, file());
    await user.click(screen.getByTestId('cst-bulk-preview-groups'));

    // It still matches by itself (nothing to map) and the file list says the layout is the older kind.
    expect(await screen.findByText(/Every file matches a saved layout/)).toBeInTheDocument();
    expect(screen.getByText('Layout: Weekly report (older product column)')).toBeInTheDocument();
    const offer = screen.getByTestId('cst-legacy-layout-sigOLD');
    expect(offer).toHaveTextContent('It keeps loading as before');
    expect(screen.getByTestId('cst-bulk-upload-submit')).toBeEnabled();

    // Re-map: the mapping step opens on what the layout maps today, with the older column flagged.
    await user.click(within(offer).getByTestId('cst-remap-sigOLD'));
    const card = await screen.findByTestId('cst-new-layout-sigOLD');
    expect(within(card).getByText(/Re-map column layout/)).toBeInTheDocument();
    expect(within(card).getByText(/Older single product column/)).toBeInTheDocument();
    await user.click(within(card).getAllByRole('button', { name: 'Open' })[0]);
    await user.click(await screen.findByRole('option', { name: /^Part number/, hidden: true }));
    await waitFor(() => expect(screen.getByTestId('cst-bulk-upload-submit')).toBeEnabled());

    await user.click(screen.getByTestId('cst-bulk-upload-submit'));
    await waitFor(() => expect(onJobsCreated).toHaveBeenCalledWith([57]));
    const fd = apiPostMock.mock.calls[1][1] as FormData;
    expect(JSON.parse(String(fd.get('layouts')))).toEqual([
      {
        signature: 'sigOLD',
        layout_id: 7,
        name: 'Weekly report',
        field_mapping: { 'Artikel Nr': 'raw_part_number_token', Stuks: 'units_sold' },
      },
    ]);
  });

  it('a saved layout that already uses the new columns can still be edited', async () => {
    apiPostMock.mockImplementation(async (path: string) => {
      if (path.endsWith('/batch-propose')) {
        return {
          group_count: 1,
          file_count: 1,
          customer_id: 20,
          targets: TARGETS,
          files: [
            {
              filename: 'amazon.csv',
              readable: true,
              columns: ['EAN', 'UPC', 'Units'],
              layout_signature: 'sigNEW',
              layout: {
                id: 9,
                name: 'Amazon daily',
                legacy_product_slot: false,
                mapping: { EAN: 'raw_barcode_token', UPC: 'raw_barcode_token', Units: 'units_sold' },
              },
              detected_mapping: {},
              samples: { EAN: ['4711'], UPC: ['1234'], Units: ['3'] },
            },
          ],
        };
      }
      return { group_count: 1, jobs: [{ outcome: 'created', import_job_id: 58, filenames: ['amazon.csv'] }] };
    });
    const { user } = renderDialog();
    await pickCustomer(user, 'Takealot');
    await user.upload(document.querySelector('input[type="file"]') as HTMLInputElement, file());
    await user.click(screen.getByTestId('cst-bulk-preview-groups'));

    expect(await screen.findByText(/Every file matches a saved layout/)).toBeInTheDocument();
    const offer = screen.getByTestId('cst-saved-layout-sigNEW');
    expect(offer).toHaveTextContent('is saved for this customer');
    expect(screen.queryByTestId('cst-legacy-layout-sigNEW')).toBeNull();

    // Editing opens the mapping step on what the layout maps today and updates that layout.
    await user.click(within(offer).getByTestId('cst-remap-sigNEW'));
    const card = await screen.findByTestId('cst-new-layout-sigNEW');
    expect(within(card).getByText(/Re-map column layout/)).toBeInTheDocument();
  });

  it('does not send a re-map unless the uploader asks for one', async () => {
    apiPostMock.mockImplementation(async (path: string) => {
      if (path.endsWith('/batch-propose')) {
        return {
          group_count: 1,
          file_count: 1,
          customer_id: 20,
          targets: TARGETS,
          files: [
            {
              filename: 'week 1.csv',
              readable: true,
              columns: ['Artikel Nr', 'Stuks'],
              layout_signature: 'sigOLD',
              layout: {
                id: 7,
                name: 'Weekly report',
                legacy_product_slot: true,
                mapping: { 'Artikel Nr': 'raw_product_token', Stuks: 'units_sold' },
              },
              detected_mapping: {},
              samples: {},
            },
          ],
        };
      }
      return { group_count: 1, jobs: [{ outcome: 'created', import_job_id: 58, filenames: ['week 1.csv'] }] };
    });
    const { user, onJobsCreated } = renderDialog();
    await pickCustomer(user, 'Takealot');
    await user.upload(document.querySelector('input[type="file"]') as HTMLInputElement, file());
    await user.click(screen.getByTestId('cst-bulk-preview-groups'));
    await screen.findByTestId('cst-legacy-layout-sigOLD');
    await user.click(screen.getByTestId('cst-bulk-upload-submit'));
    await waitFor(() => expect(onJobsCreated).toHaveBeenCalledWith([58]));
    expect((apiPostMock.mock.calls[1][1] as FormData).has('layouts')).toBe(false);
  });

  const MATCHED_PROPOSE = {
    group_count: 1,
    file_count: 1,
    customer_id: 20,
    targets: TARGETS,
    files: [
      {
        filename: 'week 1.csv',
        readable: true,
        columns: ['Barcode', 'sales'],
        layout_signature: 'sig1',
        layout: { id: 7, name: 'Weekly report' },
        detected_mapping: {},
        samples: {},
      },
    ],
  };

  async function uploadMatchedFile(user: ReturnType<typeof userEvent.setup>) {
    await pickCustomer(user, 'Takealot');
    await user.upload(document.querySelector('input[type="file"]') as HTMLInputElement, file());
    await user.click(screen.getByTestId('cst-bulk-preview-groups'));
    await screen.findByText(/Every file matches a saved layout/);
    await user.click(screen.getByTestId('cst-bulk-upload-submit'));
  }

  it('the upload returns at once; the dialog follows the worker and carries on when the job is read', async () => {
    apiPostMock.mockImplementation(async (path: string) =>
      path.endsWith('/batch-propose')
        ? MATCHED_PROPOSE
        : {
            group_count: 1,
            jobs: [
              {
                outcome: 'created',
                import_job_id: 61,
                status: 'running',
                stage: 'uploaded',
                task_id: 't-61',
                filenames: ['week 1.csv'],
              },
            ],
          }
    );
    let polls = 0;
    const base = apiGetMock.getMockImplementation()!;
    apiGetMock.mockImplementation(async (path: string, ...rest: unknown[]) => {
      if (path === '/api/v1/imports/jobs/61/dsi-progress') {
        polls += 1;
        return polls === 1
          ? { phase: 'resolving_tokens', phase_label: 'Resolving CST tokens', current_row: 400, total_rows: 1000, pct: 40 }
          : { phase: 'complete', status: 'complete', pct: 100 };
      }
      return (base as (p: string, ...r: unknown[]) => Promise<unknown>)(path, ...rest);
    });
    const { user, onJobsCreated, onClose } = renderDialog();
    await uploadMatchedFile(user);

    // While the worker reads the file: its progress, and the window can be closed.
    expect(await screen.findByTestId('cst-bulk-job-progress')).toHaveTextContent(
      'week 1.csv: Resolving CST tokens · 400 of 1,000 rows'
    );
    expect(screen.getByText(/You can close this window/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Close' })).toBeEnabled();
    expect(screen.getByTestId('cst-bulk-upload-submit')).toBeDisabled();
    expect(onJobsCreated).not.toHaveBeenCalled();

    // Read and loaded: the wizard carries on as before.
    await waitFor(() => expect(onJobsCreated).toHaveBeenCalledWith([61]), { timeout: 5000 });
    expect(onClose).toHaveBeenCalled();
    expect(apiGetMock).toHaveBeenCalledWith('/api/v1/imports/jobs/61', expect.anything());
  });

  it('shows the reason when the worker fails the load and stays open', async () => {
    apiPostMock.mockImplementation(async (path: string) =>
      path.endsWith('/batch-propose')
        ? MATCHED_PROPOSE
        : { group_count: 1, jobs: [{ outcome: 'created', import_job_id: 62, status: 'running', filenames: ['week 1.csv'] }] }
    );
    const base = apiGetMock.getMockImplementation()!;
    apiGetMock.mockImplementation(async (path: string, ...rest: unknown[]) => {
      if (path === '/api/v1/imports/jobs/62/dsi-progress') return { phase: 'failed', phase_label: 'Failed' };
      if (path === '/api/v1/imports/jobs/62')
        return { id: 62, status: 'failed', stage: 'failed', error_summary: 'No header row in week 1.csv' };
      return (base as (p: string, ...r: unknown[]) => Promise<unknown>)(path, ...rest);
    });
    const { user, onJobsCreated, onClose } = renderDialog();
    await uploadMatchedFile(user);

    expect(await screen.findByTestId('cst-bulk-job-failed')).toHaveTextContent(
      'week 1.csv: No header row in week 1.csv'
    );
    expect(onJobsCreated).toHaveBeenCalledWith([62]);
    expect(onClose).not.toHaveBeenCalled();
  });

  it('a file read with a sell-through error (completed with errors, stage failed) is shown, not swallowed', async () => {
    apiPostMock.mockImplementation(async (path: string) =>
      path.endsWith('/batch-propose')
        ? MATCHED_PROPOSE
        : { group_count: 1, jobs: [{ outcome: 'created', import_job_id: 63, status: 'running', filenames: ['week 1.csv'] }] }
    );
    const base = apiGetMock.getMockImplementation()!;
    apiGetMock.mockImplementation(async (path: string, ...rest: unknown[]) => {
      if (path === '/api/v1/imports/jobs/63')
        return { id: 63, status: 'completed_with_errors', stage: 'failed', error_summary: 'Confirm the year first' };
      return (base as (p: string, ...r: unknown[]) => Promise<unknown>)(path, ...rest);
    });
    const { user, onClose } = renderDialog();
    await uploadMatchedFile(user);
    expect(await screen.findByTestId('cst-bulk-job-failed')).toHaveTextContent('Confirm the year first');
    expect(onClose).not.toHaveBeenCalled();
  });

  it('keeps the dialog open and shows the reason when a file could not be placed', async () => {
    apiPostMock.mockImplementation(async (path: string) => {
      if (path.endsWith('/batch-propose')) {
        return {
          group_count: 1,
          file_count: 1,
          customer_id: 20,
          targets: TARGETS,
          files: [
            {
              filename: 'week 1.csv',
              readable: true,
              columns: ['Barcode', 'sales'],
              layout_signature: 'sig1',
              layout: { id: 7, name: 'Weekly report' },
              detected_mapping: {},
              samples: {},
            },
          ],
        };
      }
      return { group_count: 0, jobs: [{ outcome: 'error', filenames: ['week 1.csv'], error: 'Map the product column' }] };
    });
    const { user, onClose } = renderDialog();
    await pickCustomer(user, 'Takealot');
    await user.upload(document.querySelector('input[type="file"]') as HTMLInputElement, file());
    await user.click(screen.getByTestId('cst-bulk-preview-groups'));
    await screen.findByText(/Every file matches a saved layout/);
    await user.click(screen.getByTestId('cst-bulk-upload-submit'));
    expect(await screen.findByTestId('cst-bulk-error')).toHaveTextContent('Map the product column');
    expect(onClose).not.toHaveBeenCalled();
  });
});
