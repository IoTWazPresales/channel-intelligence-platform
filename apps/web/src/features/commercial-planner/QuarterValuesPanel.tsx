'use client';

import {
  Alert,
  Box,
  Button,
  Chip,
  MenuItem,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  TextField,
  Typography,
} from '@mui/material';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useRef, useState } from 'react';

import { apiDownloadBlob, apiGet, apiPostFormData } from '@/lib/api';

import {
  VALUES,
  refreshAfterSave,
  showValue,
  type Quarter,
  type RowStatus,
  type SavedUpload,
  type UploadPreview,
} from './quarterValues';

const STATUS: Record<RowStatus, { label: string; color: 'success' | 'info' | 'default' | 'warning' | 'error' }> = {
  new: { label: 'New', color: 'success' },
  changed: { label: 'Changed', color: 'info' },
  unchanged: { label: 'Unchanged', color: 'default' },
  empty: { label: 'Not filled in', color: 'default' },
  rejected: { label: 'Rejected', color: 'error' },
};
const SHOWN_ROWS = 300;

function message(e: unknown): string {
  return e instanceof Error ? e.message : 'Try again.';
}

function products(n: number): string {
  return `${n} product${n === 1 ? '' : 's'}`;
}

type Props = {
  /** Quarter to open on. */
  quarter?: string | null;
  /** Customer to open on. */
  customerId?: number | null;
  /** From a customer's line-up: only this customer can be chosen besides the whole quarter. */
  onlyCustomerId?: number | null;
};

/** Download a quarter's line-up products, fill in cost and reserve, upload, check, save. */
export function QuarterValuesPanel({ quarter: asked, customerId: askedCustomer, onlyCustomerId }: Props) {
  const qc = useQueryClient();
  const input = useRef<HTMLInputElement>(null);
  const [chosen, setChosen] = useState<string | null>(null);
  const [customerId, setCustomerId] = useState<number | null>(askedCustomer ?? null);
  const [file, setFile] = useState<File | null>(null);
  const [filter, setFilter] = useState<RowStatus | null>(null);

  const list = useQuery({
    queryKey: ['sku-values', 'quarters'],
    queryFn: ({ signal }) => apiGet<{ quarters: Quarter[] }>(`${VALUES}/quarters`, { signal }),
  });
  const quarters = list.data?.quarters ?? [];
  const wanted = chosen ?? asked;
  const quarter = quarters.find((q) => q.period_label === wanted) ?? (wanted ? undefined : quarters[0]);
  const customers = (quarter?.customers ?? []).filter((c) => onlyCustomerId == null || c.customer_id === onlyCustomerId);
  const customer = customers.find((c) => c.customer_id === customerId);
  const period = quarter?.period_label ?? '';
  const scope = customer ?? quarter;

  const history = useQuery({
    queryKey: ['sku-values', 'uploads', period, customer?.customer_id ?? null],
    queryFn: ({ signal }) =>
      apiGet<{ uploads: SavedUpload[] }>(
        `${VALUES}/uploads?period_label=${period}${customer ? `&customer_id=${customer.customer_id}` : ''}`,
        { signal },
      ),
    enabled: Boolean(period),
  });

  const form = (f: File) => {
    const fd = new FormData();
    fd.append('file', f);
    fd.append('period_label', period);
    if (customer) fd.append('customer_id', String(customer.customer_id));
    return fd;
  };
  const preview = useMutation({
    mutationFn: (f: File) => apiPostFormData<UploadPreview>(`${VALUES}/import-preview`, form(f)),
  });
  const save = useMutation({
    mutationFn: ({ f, fingerprint }: { f: File; fingerprint: string }) => {
      const fd = form(f);
      fd.append('fingerprint', fingerprint);
      return apiPostFormData<{ saved: number }>(`${VALUES}/import-apply`, fd);
    },
    onSuccess: () => {
      preview.reset();
      setFile(null);
      refreshAfterSave(qc);
    },
  });
  const download = useMutation({
    mutationFn: (which: 'missing' | 'all') =>
      apiDownloadBlob(
        `${VALUES}/quarter-file?period_label=${period}&products=${which}${customer ? `&customer_id=${customer.customer_id}` : ''}`,
        `costs_and_reserves_${period}${customer ? `_${customer.customer_name}` : ''}_${which}.xlsx`,
      ),
  });

  const startOver = () => {
    preview.reset();
    save.reset();
    setFile(null);
    setFilter(null);
  };
  const check = (f: File) => {
    save.reset();
    setFilter(null);
    setFile(f);
    preview.mutate(f);
  };

  if (list.isError) {
    return (
      <Alert severity="error" action={<Button size="small" color="inherit" onClick={() => void list.refetch()}>Retry</Button>}>
        The line-up quarters could not be loaded.
      </Alert>
    );
  }
  if (list.isLoading) return <Typography color="text.secondary">Loading…</Typography>;
  if (!quarters.length) return <Typography color="text.secondary">No line-up is loaded yet.</Typography>;

  const checked = preview.data;
  const rows = (checked?.rows ?? []).filter((r) => (filter ? r.status === filter : r.status !== 'unchanged' && r.status !== 'empty'));
  const whose = customer ? `${customer.customer_name} only, ${period}` : `all customers, ${period}`;
  const busy = preview.isPending || save.isPending;

  return (
    <Stack spacing={2} data-testid="quarter-values">
      <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1.5}>
        <TextField
          select
          size="small"
          label="Quarter"
          value={period}
          disabled={busy}
          onChange={(e) => {
            setChosen(e.target.value);
            startOver();
          }}
          sx={{ minWidth: 130 }}
        >
          {quarters.map((q) => (
            <MenuItem key={q.period_label} value={q.period_label}>
              {q.period_label}
            </MenuItem>
          ))}
        </TextField>
        <TextField
          select
          size="small"
          label="Save for"
          value={customer ? String(customer.customer_id) : ''}
          disabled={!quarter || busy}
          onChange={(e) => {
            setCustomerId(e.target.value ? Number(e.target.value) : null);
            startOver();
          }}
          SelectProps={{ displayEmpty: true }}
          InputLabelProps={{ shrink: true }}
          sx={{ minWidth: 240 }}
        >
          <MenuItem value="">The whole quarter</MenuItem>
          {customers.map((c) => (
            <MenuItem key={c.customer_id} value={String(c.customer_id)}>
              Only {c.customer_name}
            </MenuItem>
          ))}
        </TextField>
      </Stack>

      <Typography data-testid="quarter-values-count">
        {scope
          ? scope.missing
            ? `${scope.missing} of ${scope.products} line-up products miss a cost, reserve, promotion share, VAT or exchange rate for ${period}.`
            : `All ${scope.products} line-up products have their values for ${period}.`
          : `No line-up for ${wanted}. Choose another quarter.`}
      </Typography>

      <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1}>
        <Button
          variant={checked || !scope?.missing ? 'outlined' : 'contained'}
          disabled={!scope?.missing || download.isPending}
          onClick={() => download.mutate('missing')}
          data-testid="quarter-values-download"
        >
          Download missing products
        </Button>
        <Button variant="outlined" disabled={!scope || download.isPending} onClick={() => download.mutate('all')}>
          Download all products
        </Button>
        <Button
          variant="outlined"
          disabled={!scope || busy}
          onClick={() => input.current?.click()}
          data-testid="quarter-values-upload"
        >
          {preview.isPending ? 'Checking…' : 'Upload the filled-in file'}
        </Button>
        <input
          ref={input}
          type="file"
          aria-label="Cost and reserve file"
          accept=".xlsx,.csv"
          hidden
          onChange={(e) => {
            const f = e.target.files?.[0];
            e.target.value = '';
            if (f) check(f);
          }}
        />
      </Stack>
      <Typography variant="body2" color="text.secondary">
        Known values are filled in. A cell you leave empty keeps what is saved. Cost and reserve can come in separate files.
      </Typography>
      {download.isError ? <Alert severity="error">The download failed. {message(download.error)}</Alert> : null}
      {preview.isError ? <Alert severity="error">The file could not be checked. {message(preview.error)}</Alert> : null}
      {save.isSuccess ? (
        <Alert severity="success" onClose={() => save.reset()} data-testid="quarter-values-saved">
          Saved {products(save.data.saved)} for {whose}.
        </Alert>
      ) : null}

      {checked?.error ? (
        <Alert severity="error" data-testid="quarter-values-refused">
          {checked.error}
        </Alert>
      ) : checked ? (
        <Stack spacing={1.5} data-testid="quarter-values-preview">
          <Typography variant="subtitle1" component="h2">
            {file?.name}: nothing is saved yet
          </Typography>
          <Stack direction="row" spacing={1} useFlexGap flexWrap="wrap">
            {(Object.keys(STATUS) as RowStatus[]).map((s) => (
              <Chip
                key={s}
                label={`${STATUS[s].label} ${checked.summary[s]}`}
                color={checked.summary[s] ? STATUS[s].color : 'default'}
                variant={filter === s ? 'filled' : 'outlined'}
                disabled={!checked.summary[s]}
                aria-pressed={filter === s}
                onClick={() => setFilter(filter === s ? null : s)}
              />
            ))}
          </Stack>
          {rows.length ? (
            <TableContainer sx={{ maxHeight: 420, border: 1, borderColor: 'divider', borderRadius: 1 }}>
              <Table size="small" stickyHeader>
                <TableHead>
                  <TableRow>
                    <TableCell>Product</TableCell>
                    <TableCell>Result</TableCell>
                    <TableCell>Values</TableCell>
                  </TableRow>
                </TableHead>
                <TableBody>
                  {rows.slice(0, SHOWN_ROWS).map((r) => (
                    <TableRow key={r.row}>
                      <TableCell sx={{ verticalAlign: 'top' }}>
                        {r.sku || `Row ${r.row}`}
                        {r.product_name && r.product_name !== r.sku ? (
                          <Typography variant="body2" color="text.secondary" sx={{ display: { xs: 'none', sm: 'block' } }}>
                            {r.product_name}
                          </Typography>
                        ) : null}
                      </TableCell>
                      <TableCell sx={{ verticalAlign: 'top' }}>{STATUS[r.status].label}</TableCell>
                      <TableCell sx={{ verticalAlign: 'top' }}>
                        {r.changes.map((c) => (
                          <Box key={c.field}>
                            {c.name}: {showValue(c.field, c.old, c.old_currency)}
                            {c.old != null && c.old_from === 'no_quarter' ? ' (no quarter)' : ''} →{' '}
                            <strong>{showValue(c.field, c.new, c.currency)}</strong>
                          </Box>
                        ))}
                        {r.messages.map((m) => (
                          <Box key={m}>
                            Row {r.row}: {m}
                          </Box>
                        ))}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </TableContainer>
          ) : null}
          {rows.length > SHOWN_ROWS ? (
            <Typography variant="body2" color="text.secondary">
              The first {SHOWN_ROWS} of {rows.length} rows are shown. All are saved.
            </Typography>
          ) : null}
          {checked.summary.to_save && checked.summary.rejected ? (
            <Alert severity="warning">
              {checked.summary.rejected} rejected row{checked.summary.rejected === 1 ? ' is' : 's are'} not saved. Correct the
              file and upload it again later: the other rows will then be unchanged.
            </Alert>
          ) : null}
          {save.isError ? (
            <Alert
              severity="error"
              action={file ? <Button size="small" color="inherit" onClick={() => check(file)}>Check again</Button> : undefined}
            >
              Not saved. {message(save.error)}
            </Alert>
          ) : null}
          <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1}>
            <Button
              variant="contained"
              disabled={!checked.summary.to_save || !file || !checked.fingerprint || save.isPending}
              onClick={() => file && checked.fingerprint && save.mutate({ f: file, fingerprint: checked.fingerprint })}
              data-testid="quarter-values-save"
            >
              {save.isPending
                ? 'Saving…'
                : checked.summary.to_save
                  ? `Save ${products(checked.summary.to_save)} for ${whose}`
                  : 'Nothing to save'}
            </Button>
            <Button onClick={startOver} disabled={save.isPending}>
              Cancel
            </Button>
          </Stack>
        </Stack>
      ) : null}

      {history.data?.uploads.length ? (
        <Box data-testid="quarter-values-history">
          <Typography variant="subtitle1" component="h2" gutterBottom>
            Saved for {period}
          </Typography>
          <Stack component="ul" spacing={0.5} sx={{ m: 0, pl: 2.5 }}>
            {history.data.uploads.map((u) => (
              <Typography component="li" variant="body2" key={`${u.saved_at}${u.customer_name}${u.source_file}`}>
                {new Date(u.saved_at).toLocaleString()}, {u.saved_by ?? 'unknown'}: {u.source_file ?? 'typed in'} for{' '}
                {u.customer_name ? `${u.customer_name} only` : 'all customers'}. {products(u.products)}, {u.in_use} still in use.
              </Typography>
            ))}
          </Stack>
        </Box>
      ) : null}
    </Stack>
  );
}
