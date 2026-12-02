'use client';

import { Box, Link, Stack, Tooltip, Typography } from '@mui/material';
import { useTheme } from '@mui/material/styles';
import { useQuery } from '@tanstack/react-query';
import type { GridOptions, ICellRendererParams } from 'ag-grid-community';
import { useMemo } from 'react';

import { EnterpriseDataGrid } from '@/components/EnterpriseDataGrid';
import { ModuleDataSection } from '@/components/ModuleDataSection';
import { attentionAge } from '@/features/overview/homeDashboard';
import { paginatedGridHeight } from '@/features/plan-vs-executed/gridPagination';
import { OPS_LIST_GRID_PAGINATION, OPS_LIST_PAGE_SIZE } from '@/features/shell/opsListGridPagination';
import { useCurrentUser } from '@/features/shell/useCurrentUser';
import { SALES_MODEL_HEADER } from '@/features/tenant/lineIdentifier';
import { FactColumnPicker, FactColumnsButton } from '@/features/workbench-ui/FactColumnPicker';
import { useFactGridChrome } from '@/features/workbench-ui/gridFind';
import { Panel } from '@/features/workbench-ui/Panel';
import { ScopeBar, StatusChip } from '@/features/workbench-ui/controls';
import { apiGet } from '@/lib/api';
import { formatMonthYear } from '@/lib/formatMonthYear';
import { gridRowMetrics, gridThreeLineRowHeight } from '@/theme/gridDensity';

import { ListingCustomerScopePicker } from './ListingCustomerScopePicker';
import { useListingCustomerScope } from './listingCustomerScope';
import { usePriceMatrixColumns, type PriceMatrixColumn } from './usePriceMatrixColumns';

type MatrixCustomer = { id: number; name: string; code?: string | null };
type SrpFields = {
  srp?: number | null;
  srp_source?: string | null;
  /** ISO start date of the sell-out or line-up period the SRP came from (none for the website). */
  srp_period?: string | null;
  srp_reason?: string | null;
};
type MatrixProduct = SrpFields & {
  id: number;
  sales_model_name?: string | null;
  sku?: string | null;
  name?: string | null;
  /** Non-empty string values from dim_product.specs_json. A missing key means no column. */
  specs?: Record<string, string>;
};
type MatrixCell = SrpFields & {
  product_id: number;
  customer_id: number;
  price: number | null;
  observed_at?: string | null;
  listing_id: number | null;
  listing_url: string | null;
  in_stock: boolean;
  /** Decided by the API (in-stock prices only); the UI does no price arithmetic. */
  below_srp?: boolean;
  promo?: { name: string; window_start: string | null; window_end: string | null; promotion_type?: string } | null;
};

type MatrixPayload = {
  data_unavailable?: boolean;
  customers: MatrixCustomer[];
  products: MatrixProduct[];
  cells: MatrixCell[];
  summary?: { product_count: number; below_srp_count: number | null };
  /** The fallback order of the SRP sources, as the API applies it. */
  srp_source_order?: string[];
};

type MatrixRow = { product: MatrixProduct; cells: Record<number, MatrixCell | undefined> };

/** Words for the API's `srp_reason` codes; an unknown code is shown as it came. */
const SRP_REASON_TEXT: Record<string, string> = {
  srp_source_pending: 'SRP source not yet chosen',
  no_srp_for_product: 'No SRP',
  srp_varies_by_customer: 'Varies by customer',
};

/** Words for the API's `srp_source` codes (the SRP rule: sell-out, else line-up, else website). */
const SRP_SOURCE_TEXT: Record<string, string> = {
  sell_out_price: 'Sell-out',
  lineup_price: 'Line-up',
  website_off_promo_price: 'Website off-promo price',
};

function fmtPrice(value: number | null | undefined): string {
  if (value == null || Number.isNaN(value)) return '—';
  return value.toLocaleString(undefined, { maximumFractionDigits: 2 });
}

/** Sales model name first (house rule); SKU, then name, only when the model name is missing. */
export function productLabel(p: MatrixProduct): string {
  return p.sales_model_name || p.sku || p.name || `Product ${p.id}`;
}

function srpText(fields: SrpFields): string {
  if (fields.srp != null) return fmtPrice(fields.srp);
  return SRP_REASON_TEXT[fields.srp_reason ?? ''] ?? fields.srp_reason ?? 'No SRP';
}

/** `Sell-out · Jul 2026`: the source of an SRP and, when the API gives one, the period it came from. */
function srpSourceLabel(cell: SrpFields): string | null {
  if (!cell.srp_source) return null;
  const source = SRP_SOURCE_TEXT[cell.srp_source] ?? cell.srp_source;
  const period = formatMonthYear(cell.srp_period);
  return period ? `${source} · ${period}` : source;
}

/** `SRP 8,499 · Sell-out · Jul 2026` for a cell with an SRP; "No SRP" for a gap beside cells that have one. */
function cellSrpText(cell: MatrixCell): string | null {
  if (cell.srp != null) {
    const source = srpSourceLabel(cell);
    return source ? `SRP ${fmtPrice(cell.srp)} · ${source}` : `SRP ${fmtPrice(cell.srp)}`;
  }
  return cell.srp_reason === 'no_srp_for_product' ? SRP_REASON_TEXT.no_srp_for_product : null;
}

function ProductCell({ product }: { product: MatrixProduct }) {
  const secondary = [product.sku, product.name].filter((v) => v && v !== productLabel(product)).join(' · ');
  return (
    <Box sx={{ lineHeight: 1.2, minWidth: 0 }} data-testid={`price-matrix-product-${product.id}`}>
      <Typography variant="body2" noWrap>
        {productLabel(product)}
      </Typography>
      {secondary ? (
        <Typography variant="caption" color="text.secondary" noWrap component="div">
          {secondary}
        </Typography>
      ) : null}
    </Box>
  );
}

function PriceCell({ cell }: { cell: MatrixCell | undefined }) {
  if (!cell || cell.listing_id == null) {
    return (
      <Typography variant="body2" color="text.disabled" title="No monitored listing for this customer">
        —
      </Typography>
    );
  }
  if (cell.price == null) {
    return (
      <Typography variant="caption" color="text.secondary">
        No price yet
      </Typography>
    );
  }
  const promo = cell.promo;
  const srpText = cellSrpText(cell);
  return (
    <Box sx={{ minWidth: 0, width: '100%', lineHeight: 1.2 }}>
      <Stack direction="row" spacing={1} alignItems="center" sx={{ minWidth: 0, width: '100%' }}>
        <Box sx={{ minWidth: 0 }}>
          <Typography variant="body2" noWrap sx={{ fontVariantNumeric: 'tabular-nums' }}>
            {cell.listing_url ? (
              <Link href={cell.listing_url} target="_blank" rel="noopener noreferrer" underline="hover" color="inherit">
                {fmtPrice(cell.price)}
              </Link>
            ) : (
              fmtPrice(cell.price)
            )}
          </Typography>
          <Typography
            variant="caption"
            color="text.secondary"
            noWrap
            component="div"
            data-testid={`price-matrix-age-${cell.product_id}-${cell.customer_id}`}
          >
            {attentionAge(cell.observed_at, 'observed_at')}
          </Typography>
        </Box>
        <Stack direction="row" spacing={0.5} sx={{ flexShrink: 0 }}>
          {!cell.in_stock ? <StatusChip label="Out of stock" tone="neutral" /> : null}
          {cell.below_srp ? <StatusChip label="Below SRP" tone="warning" /> : null}
          {promo?.promotion_type ? (
            <Tooltip
              title={`${promo.name}${promo.window_start ? ` · ${promo.window_start} – ${promo.window_end ?? ''}` : ''}`}
            >
              <span>
                <StatusChip label={promo.promotion_type} tone="info" />
              </span>
            </Tooltip>
          ) : null}
        </Stack>
      </Stack>
      {srpText ? (
        <Typography
          variant="caption"
          color="text.secondary"
          noWrap
          component="div"
          data-testid={`price-matrix-cell-srp-${cell.product_id}-${cell.customer_id}`}
        >
          {srpText}
        </Typography>
      ) : null}
    </Box>
  );
}

export function PriceMatrixLens() {
  const { data: user } = useCurrentUser();
  const viewerScope = user?.tenant_id != null && user.id != null
    ? `${encodeURIComponent(user.tenant_id)}:${encodeURIComponent(user.id)}`
    : null;
  return <PriceMatrixWorkspace key={viewerScope} viewerScope={viewerScope} />;
}

function PriceMatrixWorkspace({ viewerScope }: { viewerScope: string | null }) {
  const theme = useTheme();
  const scope = useListingCustomerScope();
  const enabled = scope.hydrated && scope.selectedIds.length > 0;
  const matrix = useQuery({
    queryKey: ['listing-capture', 'price-matrix', scope.selectedIds.join(','), viewerScope],
    queryFn: ({ signal }) => {
      const params = new URLSearchParams();
      for (const id of scope.selectedIds) params.append('customer_id', String(id));
      return apiGet<MatrixPayload>(`/api/v1/listing-capture/price-matrix?${params.toString()}`, { signal });
    },
    enabled,
    staleTime: 30_000,
  });
  const matrixLoading = enabled && matrix.isLoading;

  /** Every scoped customer keeps a column; customers with more monitored listings come first (stable). */
  const customers = useMemo(() => {
    const listed = new Map<number, number>();
    for (const cell of matrix.data?.cells ?? []) {
      if (cell.listing_id != null) listed.set(cell.customer_id, (listed.get(cell.customer_id) ?? 0) + 1);
    }
    return [...(matrix.data?.customers ?? [])].sort((a, b) => (listed.get(b.id) ?? 0) - (listed.get(a.id) ?? 0));
  }, [matrix.data]);
  const rows = useMemo<MatrixRow[]>(() => {
    const byProduct = new Map<number, Record<number, MatrixCell | undefined>>();
    for (const cell of matrix.data?.cells ?? []) {
      const entry = byProduct.get(cell.product_id) ?? {};
      entry[cell.customer_id] = cell;
      byProduct.set(cell.product_id, entry);
    }
    return (matrix.data?.products ?? []).map((product) => ({ product, cells: byProduct.get(product.id) ?? {} }));
  }, [matrix.data]);

  /** A column exists only for a spec key that has a value on at least one product in this result. */
  const specKeys = useMemo(() => {
    const keys = new Set<string>();
    for (const product of matrix.data?.products ?? []) {
      for (const [key, value] of Object.entries(product.specs ?? {})) {
        if (value) keys.add(key);
      }
    }
    return [...keys].sort((a, b) => a.localeCompare(b));
  }, [matrix.data]);

  const columnDefs = useMemo<PriceMatrixColumn<MatrixRow>[]>(
    () => [
      {
        colId: 'product',
        headerName: 'Product',
        pinned: 'left',
        minWidth: 220,
        flex: 1.2,
        filter: 'agTextColumnFilter',
        floatingFilter: true,
        valueGetter: (p) => (p.data ? productLabel(p.data.product) : ''),
        getQuickFilterText: (p) => (p.data ? productLabel(p.data.product) : ''),
        tooltipValueGetter: (p) =>
          p.data ? [productLabel(p.data.product), p.data.product.sku, p.data.product.name].filter(Boolean).join(' · ') : undefined,
        cellRenderer: (p: ICellRendererParams<MatrixRow>) => (p.data ? <ProductCell product={p.data.product} /> : null),
      },
      {
        colId: 'sales_model_name',
        headerName: SALES_MODEL_HEADER,
        minWidth: 160,
        filter: 'agTextColumnFilter',
        floatingFilter: true,
        valueGetter: (p) => p.data?.product.sales_model_name?.trim() || '',
        getQuickFilterText: (p) => p.data?.product.sales_model_name?.trim() || '',
        cellRenderer: (p: ICellRendererParams<MatrixRow>) =>
          p.data ? (
            <Typography variant="body2" noWrap data-testid={`price-matrix-sales-model-${p.data.product.id}`}>
              {p.data.product.sales_model_name?.trim() || '—'}
            </Typography>
          ) : null,
      },
      {
        colId: 'srp',
        headerName: 'SRP',
        headerTooltip: 'Suggested Retail Price',
        minWidth: 150,
        filter: 'agNumberColumnFilter',
        floatingFilter: true,
        // Sort and the number filter use the amount. The cell and quick search keep the words.
        valueGetter: (p) => {
          const srp = p.data?.product.srp;
          return srp == null || Number.isNaN(srp) ? null : srp;
        },
        getQuickFilterText: (p) => (p.data ? srpText(p.data.product) : ''),
        cellRenderer: (p: ICellRendererParams<MatrixRow>) =>
          p.data ? (
            <Typography
              variant={p.data.product.srp != null ? 'body2' : 'caption'}
              color={p.data.product.srp != null ? 'text.primary' : 'text.secondary'}
              noWrap
              data-testid={`price-matrix-srp-${p.data.product.id}`}
            >
              {srpText(p.data.product)}
            </Typography>
          ) : null,
      },
      ...customers.map<PriceMatrixColumn<MatrixRow>>((c) => ({
        colId: `customer-${c.id}`,
        headerName: c.name,
        minWidth: 240,
        flex: 1,
        filter: 'agNumberColumnFilter',
        floatingFilter: true,
        valueGetter: (p) => p.data?.cells[c.id]?.price ?? null,
        getQuickFilterText: (p) => {
          const cell = p.data?.cells[c.id];
          if (!cell || cell.listing_id == null) return '';
          return [fmtPrice(cell.price), cellSrpText(cell)].filter(Boolean).join(' ');
        },
        tooltipValueGetter: (p) => {
          const cell = p.data?.cells[c.id];
          if (!cell?.observed_at) return undefined;
          const read = `Read ${new Date(cell.observed_at).toLocaleString()}`;
          const caption = cellSrpText(cell);
          return caption ? `${read} · ${caption}` : read;
        },
        cellRenderer: (p: ICellRendererParams<MatrixRow>) => <PriceCell cell={p.data?.cells[c.id]} />,
      })),
      ...specKeys.map<PriceMatrixColumn<MatrixRow>>((key) => ({
        colId: `spec:${key}`,
        headerName: key,
        hide: true,
        minWidth: 120,
        filter: 'agTextColumnFilter',
        floatingFilter: true,
        valueGetter: (p) => p.data?.product.specs?.[key] ?? '',
        getQuickFilterText: (p) => p.data?.product.specs?.[key] ?? '',
        cellRenderer: (p: ICellRendererParams<MatrixRow>) => (
          <Typography variant="body2" noWrap data-testid={`price-matrix-spec-${key}-${p.data?.product.id ?? ''}`}>
            {p.data?.product.specs?.[key] || '—'}
          </Typography>
        ),
      })),
    ],
    [customers, specKeys],
  );

  const unavailable = matrix.isError || Boolean(matrix.data?.data_unavailable);
  const gridReady = !matrixLoading && !unavailable && rows.length > 0;
  const columns = usePriceMatrixColumns(columnDefs, viewerScope, gridReady, matrixLoading);
  const chrome = useFactGridChrome('price-matrix', { viewerScope, findDisabled: !gridReady, exportDisabled: !gridReady });
  const metrics = gridRowMetrics(theme.density);
  // A priced cell stacks three text lines (price, age, SRP and its source); the shared row fits two.
  const rowHeight = gridThreeLineRowHeight(theme.density);
  const { headerHeight } = metrics;
  const gridOptions = useMemo<GridOptions<MatrixRow>>(
    () => ({
      ...OPS_LIST_GRID_PAGINATION,
      ...columns.gridEvents,
      suppressDragLeaveHidesColumns: true,
      rowHeight,
      // The floating-filter row is a second header; AG Grid sizes it to the header height.
      floatingFiltersHeight: headerHeight,
      getRowId: (p) => String(p.data.product.id),
    }),
    [columns.gridEvents, headerHeight, rowHeight],
  );

  const productCount = matrix.data?.summary?.product_count ?? rows.length;

  return (
    <Box data-testid="price-matrix-lens">
      <Panel
        title="Price comparison"
        subtitle={
          matrix.data
            ? `${productCount} products × ${customers.length} customers · latest observed shelf price per listing, with its age`
            : 'Latest observed shelf price per listing, with its age'
        }
        flush
      >
        <Stack spacing={1} sx={{ px: 2, pb: 1.5 }}>
          <ListingCustomerScopePicker scope={scope} testIdPrefix="price-matrix-customers" />
          <ScopeBar
            chips={[]}
            savedViews={gridReady && chrome.viewNames.length > 1 ? chrome.viewNames : undefined}
            savedView={chrome.active}
            onSavedView={chrome.selectView}
            filters={chrome.filters}
            trailing={(
              <Stack direction="row" spacing={1} useFlexGap flexWrap="wrap">
                <FactColumnsButton gridId="price-matrix" count={columns.visibleSpecCount} onClick={columns.openPicker} />
                {chrome.trailing}
              </Stack>
            )}
          />
        </Stack>
        <FactColumnPicker
          {...columns.pickerProps}
          title="Price comparison columns"
          description="Choose the columns to show. Drag a column header to change its position."
          factGroupLabel="Prices and specifications"
        />
        <ModuleDataSection
          isLoading={matrixLoading}
          isError={unavailable}
          error={unavailable ? new Error('The price comparison could not be loaded. Nothing here is zero because of this; try again.') : null}
          onRetry={() => void matrix.refetch()}
          isEmpty={!unavailable && !matrix.isLoading && rows.length === 0}
          empty={{
            title: enabled ? 'No scoped products with listings' : 'No customers chosen',
            description: enabled
              ? 'Add listings for in-scope products, or widen the customer picker.'
              : 'Choose one or more customers above to compare their shelf prices.',
          }}
        >
          <Box data-testid="price-matrix-table">
            <EnterpriseDataGrid<MatrixRow>
              ref={chrome.gridRef}
              quickFilterText={chrome.query}
              rowData={rows}
              columnDefs={columns.columnDefs}
              height={paginatedGridHeight(Math.max(1, Math.min(rows.length, OPS_LIST_PAGE_SIZE)), {
                rowHeight,
                headerHeight: headerHeight * 2,
              })}
              gridOptions={gridOptions}
            />
          </Box>
        </ModuleDataSection>
      </Panel>
    </Box>
  );
}
