'use client';

/**
 * Review every saved sell-through layout's money columns (Warren 2026-12-04).
 *
 * Money figures now carry their VAT basis in the name. Saved layouts were carried over to the pair
 * on each customer's VAT basis, so they load as before; here a steward checks each column, switches
 * it between ex and incl VAT or re-points it, maps a column the layout has not mapped (a promo
 * price), and saves through the existing layout service (PATCH /imports/cst/layouts/{id}).
 *
 * Evaluated CanonicalColumnMappingPanel first: it maps one file's headers for one upload; this is a
 * cross-customer table of saved layouts, so it is a separate component that reuses its labels.
 */

import {
  Alert,
  Box,
  Button,
  Chip,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  FormControl,
  IconButton,
  InputLabel,
  MenuItem,
  Select,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  ToggleButton,
  ToggleButtonGroup,
  Tooltip,
  Typography,
  useMediaQuery,
  useTheme,
} from '@mui/material';
import DeleteOutlineIcon from '@mui/icons-material/DeleteOutline';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useMemo, useState } from 'react';

import { apiGet, apiPatch, safeDisplayError } from '@/lib/api';

export type MoneyTarget = {
  value: string;
  label: string;
  group: string;
  field: string;
  field_label: string;
  basis: 'ex_vat' | 'inc_vat';
};

export type MoneyColumn = {
  column: string;
  stored_target: string;
  target: string;
  target_label: string | null;
  carried_over: boolean;
};

export type MoneyReviewLayout = {
  layout_id: number;
  layout_name: string;
  customer_id: number;
  customer_name: string;
  customer_vat_basis: 'ex_vat' | 'inc_vat';
  report_structure_type: string;
  is_hidden: boolean;
  money_columns: MoneyColumn[];
  unmapped_headers: string[];
};

export type MoneyReview = {
  layouts: MoneyReviewLayout[];
  targets: MoneyTarget[];
  money_column_count: number;
  layouts_with_money: number;
};

export const MONEY_REVIEW_QUERY_KEY = ['cst-layout-money-review'] as const;

const BASIS_LABEL: Record<string, string> = { ex_vat: 'ex VAT', inc_vat: 'incl VAT' };

/** A layout's edits: file column -> target (null unmaps). */
type Draft = Record<string, string | null>;

function splitTarget(targets: MoneyTarget[], value: string | null | undefined): MoneyTarget | undefined {
  return targets.find((t) => t.value === value);
}

function pairTarget(targets: MoneyTarget[], field: string, basis: string): string | undefined {
  return targets.find((t) => t.field === field && t.basis === basis)?.value;
}

/** Below `sm` each row stacks: the file column and its unmap button, then figure, VAT basis and status. */
const PHONE_STACKED_TABLE_SX = {
  minWidth: { xs: 0, sm: 560 },
  '& thead': { display: { xs: 'none', sm: 'table-header-group' } },
  '& tbody tr': {
    display: { xs: 'grid', sm: 'table-row' },
    gridTemplateColumns: '1fr auto',
    columnGap: 1,
    rowGap: 1,
    py: { xs: 1.25, sm: 0 },
    borderBottom: { xs: 1, sm: 0 },
    borderColor: 'divider',
  },
  '& tbody td': {
    display: { xs: 'block', sm: 'table-cell' },
    borderBottom: { xs: 'none' },
    px: { xs: 0 },
    py: { xs: 0 },
  },
  '& tbody td:nth-of-type(1)': { gridColumn: '1', gridRow: '1', alignSelf: 'center' },
  '& tbody td:nth-of-type(5)': { gridColumn: '2', gridRow: '1' },
  '& tbody td:nth-of-type(2), & tbody td:nth-of-type(3), & tbody td:nth-of-type(4)': { gridColumn: '1 / -1' },
} as const;

type RowProps = {
  layout: MoneyReviewLayout;
  column: string;
  target: string | null;
  /** The target before this edit (restored by the keep button); null for a newly mapped column. */
  original: string | null;
  carriedOver: boolean;
  isNew: boolean;
  changed: boolean;
  targets: MoneyTarget[];
  fields: { field: string; label: string }[];
  onSet: (column: string, target: string | null) => void;
  disabled: boolean;
};

function MoneyRow({ layout, column, target, original, carriedOver, isNew, changed, targets, fields, onSet, disabled }: RowProps) {
  const current = splitTarget(targets, target);
  const field = current?.field ?? '';
  const basis = current?.basis ?? layout.customer_vat_basis;
  const testId = `money-review-${layout.layout_id}-${column}`;
  return (
    <TableRow data-testid={testId} sx={{ opacity: target ? 1 : 0.6 }}>
      <TableCell sx={{ fontWeight: 600, wordBreak: 'break-word' }}>{column}</TableCell>
      <TableCell sx={{ minWidth: 200 }}>
        <FormControl size="small" fullWidth>
          <InputLabel id={`${testId}-field`}>Figure</InputLabel>
          <Select
            labelId={`${testId}-field`}
            label="Figure"
            value={field}
            disabled={disabled || !target}
            onChange={(e) => onSet(column, pairTarget(targets, String(e.target.value), basis) ?? null)}
            inputProps={{ 'data-testid': `${testId}-field` }}
          >
            {fields.map((f) => (
              <MenuItem key={f.field} value={f.field}>
                {f.label}
              </MenuItem>
            ))}
          </Select>
        </FormControl>
      </TableCell>
      <TableCell>
        <ToggleButtonGroup
          size="small"
          exclusive
          value={target ? basis : null}
          disabled={disabled || !target}
          onChange={(_, next: string | null) => {
            if (next && field) onSet(column, pairTarget(targets, field, next) ?? null);
          }}
          aria-label={`VAT basis for ${column}`}
        >
          <ToggleButton value="ex_vat" data-testid={`${testId}-ex`}>
            ex VAT
          </ToggleButton>
          <ToggleButton value="inc_vat" data-testid={`${testId}-inc`}>
            incl VAT
          </ToggleButton>
        </ToggleButtonGroup>
      </TableCell>
      <TableCell>
        <Stack direction="row" spacing={0.5} flexWrap="wrap" useFlexGap>
          {!target ? <Chip size="small" label="Will be unmapped" /> : null}
          {target && isNew ? <Chip size="small" color="info" variant="outlined" label="Newly mapped" /> : null}
          {target && !isNew && carriedOver && !changed ? (
            <Tooltip title={`Carried over on the customer's basis (${BASIS_LABEL[layout.customer_vat_basis]}); loads as before until saved`}>
              <Chip size="small" color="warning" variant="outlined" label="Carried over" />
            </Tooltip>
          ) : null}
          {target && changed && !isNew ? <Chip size="small" color="info" variant="outlined" label="Changed" /> : null}
        </Stack>
      </TableCell>
      <TableCell align="right" sx={{ width: 48 }}>
        <Tooltip title={target ? 'Unmap this column' : 'Keep this column mapped'}>
          <span>
            <IconButton
              size="small"
              disabled={disabled}
              aria-label={target ? `Unmap ${column}` : `Keep ${column}`}
              onClick={() => onSet(column, target ? null : original)}
            >
              <DeleteOutlineIcon fontSize="small" />
            </IconButton>
          </span>
        </Tooltip>
      </TableCell>
    </TableRow>
  );
}

type LayoutCardProps = {
  layout: MoneyReviewLayout;
  targets: MoneyTarget[];
  fields: { field: string; label: string }[];
  canWrite: boolean;
};

function LayoutCard({ layout, targets, fields, canWrite }: LayoutCardProps) {
  const qc = useQueryClient();
  const [draft, setDraft] = useState<Draft>({});
  const [addColumn, setAddColumn] = useState('');
  const [addField, setAddField] = useState('unit_promo_price');
  const [addBasis, setAddBasis] = useState<string>(layout.customer_vat_basis);

  const save = useMutation({
    mutationFn: () => {
      // Every money column is stored with its basis in the name, carried-over ones included.
      const body: Draft = {};
      for (const c of layout.money_columns) body[c.column] = c.target;
      Object.assign(body, draft);
      return apiPatch(`/api/v1/imports/cst/layouts/${layout.layout_id}`, { money_mapping: body });
    },
    onSuccess: () => {
      setDraft({});
      void qc.invalidateQueries({ queryKey: MONEY_REVIEW_QUERY_KEY });
      void qc.invalidateQueries({ queryKey: ['cst-layouts'] });
    },
  });

  const rows = useMemo(() => {
    const out = layout.money_columns.map((c) => ({
      column: c.column,
      target: c.column in draft ? draft[c.column] : c.target,
      original: c.target as string | null,
      carriedOver: c.carried_over,
      isNew: false,
      changed: c.column in draft && draft[c.column] !== c.target,
    }));
    for (const [column, target] of Object.entries(draft)) {
      if (!layout.money_columns.some((c) => c.column === column)) {
        out.push({ column, target, original: null, carriedOver: false, isNew: true, changed: true });
      }
    }
    return out;
  }, [layout.money_columns, draft]);

  const unmapped = layout.unmapped_headers.filter((h) => !(h in draft));
  const carried = layout.money_columns.filter((c) => c.carried_over).length;
  const dirty = Object.keys(draft).length > 0 || carried > 0;
  const setColumn = (column: string, target: string | null) => setDraft((d) => ({ ...d, [column]: target }));

  return (
    <Box
      data-testid={`money-review-layout-${layout.layout_id}`}
      sx={{ border: 1, borderColor: 'divider', borderRadius: 1, p: { xs: 1.5, md: 2 } }}
    >
      <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1} alignItems={{ sm: 'center' }} justifyContent="space-between">
        <Box sx={{ minWidth: 0 }}>
          <Typography variant="subtitle1" fontWeight={600} sx={{ wordBreak: 'break-word' }}>
            {layout.customer_name}
          </Typography>
          <Typography variant="body2" color="text.secondary" sx={{ wordBreak: 'break-word' }}>
            {layout.layout_name} · customer basis {BASIS_LABEL[layout.customer_vat_basis]}
          </Typography>
        </Box>
        <Stack direction="row" spacing={1} alignItems="center">
          {carried > 0 && Object.keys(draft).length === 0 ? (
            <Chip size="small" color="warning" label={`${carried} carried over`} />
          ) : null}
          <Button
            variant="contained"
            size="small"
            disabled={!canWrite || !dirty || save.isPending}
            onClick={() => save.mutate()}
            data-testid={`money-review-save-${layout.layout_id}`}
          >
            {save.isPending ? 'Saving…' : 'Save layout'}
          </Button>
        </Stack>
      </Stack>
      {save.isError ? (
        <Alert severity="error" sx={{ mt: 1 }}>
          {safeDisplayError(save.error)}
        </Alert>
      ) : null}
      {save.isSuccess ? (
        <Alert severity="success" sx={{ mt: 1 }}>
          Saved. The next upload with this layout reads its money columns this way.
        </Alert>
      ) : null}

      {rows.length ? (
        <TableContainer sx={{ mt: 1, overflowX: 'auto' }}>
          <Table size="small" sx={PHONE_STACKED_TABLE_SX}>
            <TableHead>
              <TableRow>
                <TableCell>File column</TableCell>
                <TableCell>Figure</TableCell>
                <TableCell>VAT basis</TableCell>
                <TableCell>Status</TableCell>
                <TableCell />
              </TableRow>
            </TableHead>
            <TableBody>
              {rows.map((r) => (
                <MoneyRow
                  key={r.column}
                  layout={layout}
                  column={r.column}
                  target={r.target}
                  original={r.original}
                  carriedOver={r.carriedOver}
                  isNew={r.isNew}
                  changed={r.changed}
                  targets={targets}
                  fields={fields}
                  onSet={setColumn}
                  disabled={!canWrite}
                />
              ))}
            </TableBody>
          </Table>
        </TableContainer>
      ) : (
        <Typography variant="body2" color="text.secondary" sx={{ mt: 1 }}>
          No money columns mapped.
        </Typography>
      )}

      {unmapped.length && canWrite ? (
        <Stack
          direction={{ xs: 'column', md: 'row' }}
          spacing={1}
          alignItems={{ md: 'center' }}
          sx={{ mt: 1.5 }}
          data-testid={`money-review-add-${layout.layout_id}`}
        >
          <Typography variant="body2" sx={{ minWidth: 150 }}>
            Map another column
          </Typography>
          <FormControl size="small" sx={{ minWidth: 200 }}>
            <InputLabel id={`add-col-${layout.layout_id}`}>Column</InputLabel>
            <Select
              labelId={`add-col-${layout.layout_id}`}
              label="Column"
              value={addColumn}
              onChange={(e) => setAddColumn(String(e.target.value))}
            >
              {unmapped.map((h) => (
                <MenuItem key={h} value={h}>
                  {h}
                </MenuItem>
              ))}
            </Select>
          </FormControl>
          <FormControl size="small" sx={{ minWidth: 200 }}>
            <InputLabel id={`add-field-${layout.layout_id}`}>Figure</InputLabel>
            <Select
              labelId={`add-field-${layout.layout_id}`}
              label="Figure"
              value={addField}
              onChange={(e) => setAddField(String(e.target.value))}
            >
              {fields.map((f) => (
                <MenuItem key={f.field} value={f.field}>
                  {f.label}
                </MenuItem>
              ))}
            </Select>
          </FormControl>
          <ToggleButtonGroup
            size="small"
            exclusive
            value={addBasis}
            onChange={(_, next: string | null) => next && setAddBasis(next)}
            aria-label="VAT basis for the new column"
          >
            <ToggleButton value="ex_vat">ex VAT</ToggleButton>
            <ToggleButton value="inc_vat">incl VAT</ToggleButton>
          </ToggleButtonGroup>
          <Button
            variant="outlined"
            size="small"
            disabled={!addColumn}
            onClick={() => {
              const t = pairTarget(targets, addField, addBasis);
              if (t) setColumn(addColumn, t);
              setAddColumn('');
            }}
          >
            Add
          </Button>
        </Stack>
      ) : null}
    </Box>
  );
}

export type CstLayoutMoneyReviewDialogProps = {
  open: boolean;
  onClose: () => void;
  canWrite: boolean;
};

export function CstLayoutMoneyReviewDialog({ open, onClose, canWrite }: CstLayoutMoneyReviewDialogProps) {
  const theme = useTheme();
  const narrow = useMediaQuery(theme.breakpoints.down('md'));
  const review = useQuery({
    queryKey: MONEY_REVIEW_QUERY_KEY,
    queryFn: ({ signal }) => apiGet<MoneyReview>('/api/v1/imports/cst/layouts/money-review', { signal }),
    enabled: open,
  });
  const targets = useMemo(() => review.data?.targets ?? [], [review.data]);
  const fields = useMemo(() => {
    const seen = new Map<string, string>();
    for (const t of targets) if (!seen.has(t.field)) seen.set(t.field, t.field_label);
    return [...seen.entries()].map(([field, label]) => ({ field, label }));
  }, [targets]);
  const layouts = review.data?.layouts ?? [];

  return (
    <Dialog open={open} onClose={onClose} fullScreen={narrow} maxWidth="lg" fullWidth data-testid="cst-money-review">
      <DialogTitle>Review money columns</DialogTitle>
      <DialogContent dividers>
        <Stack spacing={2}>
          <Typography variant="body2" color="text.secondary">
            Every money figure now says whether it is ex or incl VAT. Saved layouts were carried over on each
            customer&apos;s VAT basis, so they load as before. Check each column, switch its basis or figure, map a
            promo price if the file has one, then save the layout.
          </Typography>
          {review.isError ? <Alert severity="error">{safeDisplayError(review.error)}</Alert> : null}
          {review.isLoading ? <Typography variant="body2">Loading layouts…</Typography> : null}
          {review.data ? (
            <Typography variant="body2" data-testid="cst-money-review-count">
              {review.data.money_column_count} money columns across {review.data.layouts_with_money} layouts
            </Typography>
          ) : null}
          {layouts.map((lay) => (
            <LayoutCard key={lay.layout_id} layout={lay} targets={targets} fields={fields} canWrite={canWrite} />
          ))}
        </Stack>
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>Close</Button>
      </DialogActions>
    </Dialog>
  );
}
