'use client';

import {
  Alert,
  Button,
  MenuItem,
  Paper,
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
import { useEffect, useState } from 'react';

import { apiGet, apiPost, apiPut, safeDisplayError } from '@/lib/api';

/** BACKLOG-349: a sale counts once when it arrives in a distributor's own file and in a combined file. */
type MovedRows = { job_id: number; file_name: string | null; reason: string; rows: number; units: number; return_units: number };

type DistributorFileKind = {
  distributor_id: number;
  distributor_name: string | null;
  kind: string | null;
  suggested: string;
  chosen_by: string | null;
  rows: number;
  units: number;
  return_units: number;
  products: number;
  first_date: string;
  last_date: string;
  open_customer_rows: number;
  open_customer_units: number;
  files_of_two_kinds: boolean;
  gave_way_to: MovedRows[];
  took_over_from: MovedRows[];
};

export type FileKinds = {
  job_id: number;
  loaded: boolean;
  kinds: Array<{ value: string; label: string }>;
  distributors: DistributorFileKind[];
};

type KindEffect = {
  distributor_id: number;
  distributor_name: string | null;
  rows_stop: number;
  units_stop: number;
  return_units_stop: number;
  rows_back: number;
  units_back: number;
  return_units_back: number;
  own_rows_not_counted: number;
  own_units_not_counted: number;
  own_return_units_not_counted: number;
  files: Array<{ from_job_id: number; from_file: string | null; to_job_id: number; to_file: string | null; rows: number; units: number; return_units: number }>;
};

const n = (v: number) => v.toLocaleString(undefined, { maximumFractionDigits: 1 });
const rowsAndUnits = (rows: number, units: number, back: number) =>
  `${n(rows)} ${rows === 1 ? 'row' : 'rows'} (${n(units)} units sold${back ? `, ${n(back)} returned` : ''})`;
const file = (name: string | null, job: number) => name ?? `import ${job}`;

function effectLines(e: KindEffect): string[] {
  const out = e.files.map(
    (f) =>
      `${rowsAndUnits(f.rows, f.units, f.return_units)} of ${file(f.from_file, f.from_job_id)} stop counting; ${file(f.to_file, f.to_job_id)} counts instead.`
  );
  if (e.own_rows_not_counted) {
    out.push(
      `${rowsAndUnits(e.own_rows_not_counted, e.own_units_not_counted, e.own_return_units_not_counted)} of this file will not count: another loaded file goes first for those days and products.`
    );
  }
  if (e.rows_back) out.push(`${rowsAndUnits(e.rows_back, e.units_back, e.return_units_back)} start counting again.`);
  return out;
}

export function DsiFileKinds({ importJobId, disabled = false }: { importJobId: number; disabled?: boolean }) {
  const qc = useQueryClient();
  const key = ['dsi-file-kinds', importJobId];
  const root = `/api/v1/imports/jobs/${importJobId}`;
  const [draft, setDraft] = useState<Record<number, string>>({});
  useEffect(() => setDraft({}), [importJobId]);

  const { data, error } = useQuery({
    queryKey: key,
    queryFn: ({ signal }) => apiGet<FileKinds>(`${root}/file-kinds`, { signal }),
    // An apply in the worker or a matched customer changes this while the page is open.
    staleTime: 0,
    refetchInterval: 15_000,
  });
  const asList = (by: Record<number, string>) => Object.entries(by).map(([d, kind]) => ({ distributor_id: Number(d), kind }));
  const kinds = asList(draft);
  const changed = kinds.length > 0;
  const preview = useQuery({
    queryKey: [...key, 'preview', draft],
    queryFn: ({ signal }) => apiPost<{ distributors: KindEffect[] }>(`${root}/file-kinds/preview`, { kinds }, { signal }),
    enabled: Boolean(data?.distributors.length) && (changed || !data?.loaded),
  });
  const save = useMutation({
    mutationFn: (by: Record<number, string>) => apiPut<FileKinds>(`${root}/file-kinds`, { kinds: asList(by) }),
    onSuccess: (next) => {
      qc.setQueryData(key, next);
      setDraft({});
      void qc.invalidateQueries({ queryKey: [...key, 'preview'] });
    },
  });
  const addRows = useMutation({ mutationFn: () => apiPost(`${root}/add-matched-rows`) });

  if (error) return <Alert severity="error">{safeDisplayError(error)}</Alert>;
  if (!data?.distributors.length) return null;
  const openRows = data.distributors.reduce((t, d) => t + d.open_customer_rows, 0);
  const openUnits = data.distributors.reduce((t, d) => t + d.open_customer_units, 0);
  const effects = (changed || !data.loaded ? (preview.data?.distributors ?? []) : [])
    .map((e) => ({ id: e.distributor_id, name: e.distributor_name, lines: effectLines(e) }))
    .filter((e) => e.lines.length > 0);

  return (
    <Stack spacing={1} data-testid="dsi-file-kinds">
      {openRows > 0 ? (
        <Alert
          severity="warning"
          data-testid="dsi-open-customers"
          action={
            data.loaded ? (
              <Button color="inherit" size="small" disabled={disabled || addRows.isPending || addRows.isSuccess} onClick={() => addRows.mutate()}>
                Add matched rows
              </Button>
            ) : null
          }
        >
          {n(openRows)} {openRows === 1 ? 'row' : 'rows'} with {n(openUnits)} units {openRows === 1 ? 'waits' : 'wait'} for a customer and{' '}
          {data.loaded ? 'are not in the figures yet' : 'will not be loaded yet'}. The other rows{' '}
          {data.loaded ? 'are loaded' : 'can be applied now'}. Once you match a customer, its rows are added.
          {addRows.isSuccess ? ' Adding the rows that are matched by now; this can take a few minutes.' : ''}
        </Alert>
      ) : null}
      {data.distributors.some((d) => d.files_of_two_kinds) ? (
        <Alert severity="error" data-testid="dsi-files-of-two-kinds">
          This upload holds a file with invoice numbers and a file without them for{' '}
          {data.distributors.filter((d) => d.files_of_two_kinds).map((d) => d.distributor_name ?? 'a distributor').join(', ')}. A sale that is in
          both would count twice. Load these files as separate imports.
        </Alert>
      ) : null}
      {addRows.isError ? <Alert severity="error">{safeDisplayError(addRows.error)}</Alert> : null}
      <Paper variant="outlined" sx={{ p: 1.5 }}>
        <Typography variant="subtitle2">Where each distributor&apos;s sales come from</Typography>
        <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>
          A sale counts once. A distributor&apos;s own file goes first for its days and products, then a combined file, then an own file
          without customer names.
        </Typography>
        <TableContainer>
          <Table size="small" aria-label="Kind of file per distributor">
            <TableHead>
              <TableRow>
                <TableCell>Distributor</TableCell>
                <TableCell>Kind of file</TableCell>
                <TableCell>Sales dates</TableCell>
                <TableCell align="right">Products</TableCell>
                <TableCell align="right">Units sold</TableCell>
                <TableCell align="right">Units returned</TableCell>
                <TableCell>Not counted twice</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {data.distributors.map((d) => {
                const value = draft[d.distributor_id] ?? d.kind ?? '';
                const suggested = data.kinds.find((k) => k.value === d.suggested)?.label;
                return (
                  <TableRow key={d.distributor_id}>
                    <TableCell>{d.distributor_name ?? '—'}</TableCell>
                    <TableCell sx={{ minWidth: 240 }}>
                      <TextField
                        select
                        size="small"
                        fullWidth
                        value={value}
                        disabled={disabled || save.isPending}
                        onChange={(e) => {
                          const next = { ...draft };
                          if (e.target.value === d.kind) delete next[d.distributor_id];
                          else next[d.distributor_id] = e.target.value;
                          setDraft(next);
                          // Nothing is stored yet, so the choice is kept at once and "Apply" uses it.
                          if (!data.loaded && next[d.distributor_id]) save.mutate({ [d.distributor_id]: e.target.value });
                        }}
                        slotProps={{ htmlInput: { 'aria-label': `Kind of file for ${d.distributor_name ?? 'this distributor'}` } }}
                        helperText={
                          !d.kind ? `Not set. Looks like: ${suggested}` : value !== d.suggested ? `Looks like: ${suggested}` : undefined
                        }
                      >
                        {data.kinds.map((k) => (
                          <MenuItem key={k.value} value={k.value}>
                            {k.label}
                          </MenuItem>
                        ))}
                      </TextField>
                    </TableCell>
                    <TableCell sx={{ whiteSpace: 'nowrap' }}>
                      {d.first_date} to {d.last_date}
                    </TableCell>
                    <TableCell align="right">{n(d.products)}</TableCell>
                    <TableCell align="right">{n(d.units)}</TableCell>
                    <TableCell align="right">{n(d.return_units)}</TableCell>
                    <TableCell>
                      {d.gave_way_to.map((m) => (
                        <Typography variant="body2" key={`g${m.job_id}`}>
                          {rowsAndUnits(m.rows, m.units, m.return_units)} of this file stopped counting; {file(m.file_name, m.job_id)} counts
                          instead.
                        </Typography>
                      ))}
                      {d.took_over_from.map((m) => (
                        <Typography variant="body2" key={`t${m.job_id}`}>
                          Counts instead of {rowsAndUnits(m.rows, m.units, m.return_units)} of {file(m.file_name, m.job_id)}.
                        </Typography>
                      ))}
                      {!d.gave_way_to.length && !d.took_over_from.length ? '—' : null}
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </TableContainer>
        {preview.isError ? <Alert severity="error" sx={{ mt: 1 }}>{safeDisplayError(preview.error)}</Alert> : null}
        {effects.length > 0 ? (
          <Alert severity="info" sx={{ mt: 1 }} data-testid="dsi-file-kinds-effect">
            {data.loaded ? 'If you save this:' : 'When you apply this file:'}
            {effects.map((e) => (
              <Typography variant="body2" key={e.id}>
                <strong>{e.name}</strong>: {e.lines.join(' ')}
              </Typography>
            ))}
          </Alert>
        ) : null}
        {changed && data.loaded && preview.isSuccess && effects.length === 0 ? (
          <Alert severity="info" sx={{ mt: 1 }}>No figures change.</Alert>
        ) : null}
        {save.isError ? <Alert severity="error" sx={{ mt: 1 }}>{safeDisplayError(save.error)}</Alert> : null}
        {changed && data.loaded ? (
          <Stack direction="row" spacing={1} sx={{ mt: 1 }}>
            <Button
              variant="contained"
              size="small"
              disabled={disabled || save.isPending || !preview.isSuccess}
              onClick={() => save.mutate(draft)}
            >
              Save
            </Button>
            <Button size="small" disabled={save.isPending} onClick={() => setDraft({})}>
              Cancel
            </Button>
          </Stack>
        ) : null}
      </Paper>
    </Stack>
  );
}
