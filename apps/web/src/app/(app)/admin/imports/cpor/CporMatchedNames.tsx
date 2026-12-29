'use client';

import {
  Alert,
  Box,
  Button,
  Checkbox,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  FormControlLabel,
  MenuItem,
  Paper,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableRow,
  TextField,
  Typography,
} from '@mui/material';
import { keepPreviousData, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';

import { StewardPendingButton } from '@/features/import-steward/StewardPendingButton';
import { safeDisplayError } from '@/lib/api';

import { fetchCporMatchedNames, previewCporUndo, undoCporMatches } from './cporHistoricalImportApi';
import type { CporEntityTabId, CporMatchedName, CporUndoAnswer } from './cporHistoricalSteward.config';
import { useCporImporter } from './cporImporter';
import { count } from './CporProductVersions';
import type { CporSaveTarget } from './useCporSaves';

const KIND: Record<CporEntityTabId, string> = { product: 'Product', customer: 'Customer', distributor: 'Distributor', case: 'Case' };
const HOW: Record<CporMatchedName['how'], string> = {
  whole_name: 'Whole name',
  apply_ready: 'Apply all ready',
  created: 'New record created',
  rows: 'Saved version',
};
const matches = (n: number) => `${n.toLocaleString('en-GB')} ${n === 1 ? 'match' : 'matches'}`;

/** More than this is found with the filter. */
const SHOWN = 200;

export const matchedKey = (key: string) => `matched:${key}`;

const when = (iso: string | null) => (iso
  ? new Date(iso).toLocaleString('en-GB', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
  : 'date not recorded');

/** Rows that an undo does not touch, because apply has written them already. */
const loadedAlready = (payments: boolean) => (payments
  ? 'these payments are already in CIP and stay as they are'
  : 'their cases are already loaded in CIP');

export function undoneText(answer: CporUndoAnswer, payments = false): string {
  const { totals, results } = answer;
  const forgotten = results.filter((r) => r.forgotten).length;
  return [
    `${matches(totals.ok_count)} set back to open: ${count(totals.rows, 'row')}.`,
    totals.stay_loaded ? `${count(totals.stay_loaded, 'row')} stayed, because ${loadedAlready(payments)}.` : null,
    totals.stay_other ? `${count(totals.stay_other, 'row')} stayed, because another match made them.` : null,
    forgotten ? `${count(forgotten, 'name')} forgotten for future imports.` : null,
    ...results.filter((r) => !r.ok).map((r) => `Not done${r.token ? `: ${r.token}` : ''}. ${r.detail ?? ''}`),
  ].filter(Boolean).join(' ');
}

/** What people matched in this job, to set one or several back to open. */
export function CporMatchedNames({
  importJobId,
  listReadAt,
  busy,
  mayForget,
  lockLabel,
  onSave,
}: {
  importJobId: number;
  /** When the open list was read: a new list can mean new matches here. */
  listReadAt: number;
  busy: boolean;
  /** A steward or an admin. Others undo without forgetting. */
  mayForget: boolean;
  lockLabel: (key: string) => string | null;
  /** Locks these lines, runs the save and reads the open list again after it. */
  onSave: (targets: CporSaveTarget[], send: () => Promise<unknown>) => void;
}) {
  const qc = useQueryClient();
  const { id: importer, payments, steward, tabs } = useCporImporter();
  const [open, setOpen] = useState(false);
  const [ticked, setTicked] = useState<ReadonlySet<string>>(() => new Set());
  const [search, setSearch] = useState('');
  const [kind, setKind] = useState<CporEntityTabId | 'all'>('all');
  const [checking, setChecking] = useState(false);
  const [asking, setAsking] = useState<CporUndoAnswer | null>(null);
  const [message, setMessage] = useState<{ severity: 'success' | 'warning' | 'error'; text: string } | null>(null);
  const root = [...steward.candidatesRootQueryKey(importJobId), 'matched'];
  const query = useQuery({
    queryKey: [...root, listReadAt],
    enabled: open,
    queryFn: ({ signal }) => fetchCporMatchedNames(importJobId, signal, importer),
    refetchOnWindowFocus: false,
    placeholderData: keepPreviousData,
  });
  const names = query.data?.names ?? [];
  const needle = search.trim().toLowerCase();
  const fitting = names.filter((n) => (kind === 'all' || n.entity === kind) &&
    (!needle || `${n.token} ${n.target} ${n.by ?? ''}`.toLowerCase().includes(needle)));
  const shown = fitting.slice(0, SHOWN);
  const lockOf = (n: CporMatchedName) => lockLabel(matchedKey(n.key));
  const free = shown.filter((n) => lockOf(n) == null);
  const chosen = free.filter((n) => ticked.has(n.key));
  const all = free.length > 0 && chosen.length === free.length;

  const ask = async (which: CporMatchedName[]) => {
    setChecking(true);
    setMessage(null);
    try {
      setAsking(await previewCporUndo(importJobId, which.map((n) => n.key), importer));
    } catch (e) {
      setMessage({ severity: 'error', text: safeDisplayError(e) });
    } finally {
      setChecking(false);
    }
  };

  const undo = (preview: CporUndoAnswer, forget: string[]) => {
    const going = preview.results.filter((r) => r.ok);
    setAsking(null);
    setTicked(new Set());
    onSave(going.map((r) => ({ key: matchedKey(r.key), label: r.token ?? r.key, partial: true })), async () => {
      try {
        const answer = await undoCporMatches({
          jobId: importJobId, importer, keys: going.map((r) => r.key), forget,
          expectedRows: Object.fromEntries(going.map((r) => [r.key, r.row_count])),
        });
        const done = new Map(answer.results.filter((r) => r.ok).map((r) => [r.key, r.stay_loaded]));
        // At once, also when this list is read again only later.
        qc.setQueriesData<{ names: CporMatchedName[] }>({ queryKey: root }, (old) => old && {
          names: old.names.flatMap((n) => (!done.has(n.key) ? [n] : done.get(n.key) ? [{ ...n, row_count: done.get(n.key)! }] : [])),
        });
        setMessage({ severity: answer.totals.not_ok_count ? 'warning' : 'success', text: undoneText(answer, payments) });
      } catch (e) {
        setMessage({ severity: 'error', text: safeDisplayError(e) });
        throw e;
      }
    });
  };

  return (
    <Paper variant="outlined" sx={{ p: 1.5 }} data-testid="cpor-matched-names">
      <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
        <Typography variant="subtitle2">Matched names{open && query.data ? ` (${names.length})` : ''}</Typography>
        <Typography variant="caption" color="text.secondary">
          What people matched in this import. A match can be set back to open.
        </Typography>
        <Box sx={{ flexGrow: 1 }} />
        {open ? (
          <StewardPendingButton
            size="small"
            variant="outlined"
            pending={checking}
            pendingLabel="Checking…"
            disabled={busy || checking || !chosen.length}
            onClick={() => void ask(chosen)}
            data-testid="cpor-matched-undo-selected"
          >
            Set selected back to open ({chosen.length})
          </StewardPendingButton>
        ) : null}
        <Button size="small" onClick={() => setOpen(!open)} aria-expanded={open} data-testid="cpor-matched-toggle">
          {open ? 'Hide' : 'Show'}
        </Button>
      </Stack>
      {message ? (
        <Alert severity={message.severity} sx={{ mt: 1 }} onClose={() => setMessage(null)} data-testid="cpor-matched-message">
          {message.text}
        </Alert>
      ) : null}
      {open ? (
        <Stack spacing={1} sx={{ mt: 1 }}>
          {query.isLoading ? <Typography variant="body2">Reading the matched names…</Typography> : null}
          {query.isError ? <Alert severity="error">{safeDisplayError(query.error)}</Alert> : null}
          {query.data ? (
            <>
              <Stack direction="row" spacing={1}>
                <TextField size="small" fullWidth label="Find a name, record or person" value={search}
                  onChange={(e) => setSearch(e.target.value)} />
                <TextField select size="small" label="Type" value={kind} sx={{ minWidth: 120 }}
                  onChange={(e) => setKind(e.target.value as CporEntityTabId | 'all')}
                  SelectProps={{ SelectDisplayProps: { 'data-testid': 'cpor-matched-kind' } as object }}>
                  <MenuItem value="all">All</MenuItem>
                  {tabs.map(({ id }) => <MenuItem key={id} value={id}>{KIND[id]}</MenuItem>)}
                </TextField>
              </Stack>
              {fitting.length ? (
                <Box sx={{ overflow: 'auto', maxHeight: 360 }}>
                  <Table size="small" stickyHeader>
                    <TableHead>
                      <TableRow>
                        <TableCell padding="checkbox">
                          <Checkbox size="small" checked={all} indeterminate={chosen.length > 0 && !all}
                            onChange={() => setTicked(all ? new Set() : new Set(free.map((n) => n.key)))}
                            inputProps={{ 'aria-label': 'Select all matched names shown' }} />
                        </TableCell>
                        <TableCell>Name</TableCell>
                        <TableCell>Actions</TableCell>
                        <TableCell>Matched to</TableCell>
                        <TableCell align="right">Rows</TableCell>
                        <TableCell>Type</TableCell>
                        <TableCell>How</TableCell>
                        <TableCell>By</TableCell>
                        <TableCell>When</TableCell>
                      </TableRow>
                    </TableHead>
                    <TableBody>
                      {shown.map((n) => {
                        const lock = lockOf(n);
                        return (
                          <TableRow key={n.key} sx={lock ? { opacity: 0.5 } : undefined}>
                            <TableCell padding="checkbox">
                              <Checkbox size="small" disabled={lock != null} checked={ticked.has(n.key)}
                                onChange={() => setTicked((prev) => {
                                  const next = new Set(prev);
                                  if (!next.delete(n.key)) next.add(n.key);
                                  return next;
                                })}
                                inputProps={{ 'aria-label': `Select ${n.token} matched to ${n.target}` }} />
                            </TableCell>
                            <TableCell sx={{ overflowWrap: 'anywhere', minWidth: 130 }}>{n.token}</TableCell>
                            <TableCell>
                              <Button size="small" sx={{ whiteSpace: 'nowrap' }} disabled={busy || checking || lock != null}
                                onClick={() => void ask([n])} data-testid={`cpor-matched-undo-${n.key}`}>
                                {lock ?? 'Set back to open'}
                              </Button>
                            </TableCell>
                            <TableCell sx={{ overflowWrap: 'anywhere', minWidth: 180 }}>{n.target}</TableCell>
                            <TableCell align="right">{n.row_count.toLocaleString('en-GB')}</TableCell>
                            <TableCell>{KIND[n.entity]}</TableCell>
                            <TableCell sx={{ minWidth: 120 }}>
                              {HOW[n.how]}{n.level && n.level !== 'low' ? `, ${n.level === 'high' ? 'High' : 'Medium'}` : ''}
                            </TableCell>
                            <TableCell>{n.by ?? 'Not recorded'}</TableCell>
                            <TableCell sx={{ whiteSpace: 'nowrap' }}>{when(n.at)}</TableCell>
                          </TableRow>
                        );
                      })}
                    </TableBody>
                  </Table>
                </Box>
              ) : (
                <Typography variant="body2">
                  {names.length ? 'No matched name fits this filter.' : 'Nobody has matched a name in this import yet.'}
                </Typography>
              )}
              {fitting.length > SHOWN ? (
                <Typography variant="caption" color="text.secondary">
                  The newest {SHOWN} of {fitting.length} are shown. Use the filter to find others.
                </Typography>
              ) : null}
            </>
          ) : null}
        </Stack>
      ) : null}
      {asking ? (
        <UndoDialog preview={asking} mayForget={mayForget} busy={busy} onClose={() => setAsking(null)}
          onConfirm={(forget) => undo(asking, forget)} />
      ) : null}
    </Paper>
  );
}

function UndoDialog({
  preview, mayForget, busy, onClose, onConfirm,
}: {
  preview: CporUndoAnswer;
  mayForget: boolean;
  busy: boolean;
  onClose: () => void;
  onConfirm: (forget: string[]) => void;
}) {
  const { payments } = useCporImporter();
  const [forget, setForget] = useState<ReadonlySet<string>>(() => new Set());
  const { results, totals } = preview;
  const remembered = results.filter((r) => r.ok && r.remembered);
  const set = (keys: string[], on: boolean) => setForget((prev) => {
    const next = new Set(prev);
    keys.forEach((k) => (on ? next.add(k) : next.delete(k)));
    return next;
  });
  return (
    <Dialog open onClose={onClose} maxWidth="md" fullWidth data-testid="cpor-matched-dialog">
      <DialogTitle>Set matches back to open</DialogTitle>
      <DialogContent dividers>
        <Typography variant="body2" sx={{ mb: 1 }}>
          {count(totals.rows, 'row')} of {matches(totals.ok_count)} go back to open. This choice is not suggested
          again as an earlier choice, also not after validating again or in a new import of the same rows. A customer or
          distributor record that was created stays.
        </Typography>
        {mayForget && remembered.length > 1 ? (
          <FormControlLabel
            control={<Checkbox size="small" checked={remembered.every((r) => forget.has(r.key))}
              onChange={(_, on) => set(remembered.map((r) => r.key), on)} />}
            label={`Forget all ${remembered.length} remembered names for future imports`}
          />
        ) : null}
        {results.map((r) => (
          <Box key={r.key} sx={{ borderTop: 1, borderColor: 'divider', py: 1, overflowWrap: 'anywhere' }}>
            <Typography variant="body2">{r.token ?? 'This match'}{r.target ? <> → <strong>{r.target}</strong></> : null}</Typography>
            {r.ok ? (
              <Typography variant="body2">{count(r.row_count, 'row')} back to open</Typography>
            ) : (
              <Typography variant="body2" color="warning.main">Not possible. {r.detail}</Typography>
            )}
            {r.ok && r.stay_loaded ? (
              <Typography variant="body2" color="warning.main">
                {count(r.stay_loaded, 'row')} stay: {loadedAlready(payments)}.
              </Typography>
            ) : null}
            {r.stay_other ? (
              <Typography variant="body2" color="text.secondary">
                {count(r.stay_other, 'other row')} of this name stay: another match made them.
              </Typography>
            ) : null}
            {r.ok && r.remembered ? (mayForget ? (
              <FormControlLabel
                control={<Checkbox size="small" checked={forget.has(r.key)} onChange={(_, on) => set([r.key], on)} />}
                label={`This name is remembered for future imports. Forget ${r.token} too`}
              />
            ) : (
              <Typography variant="body2" color="text.secondary">
                This name is remembered for future imports. A steward or an admin can have it forgotten.
              </Typography>
            )) : null}
          </Box>
        ))}
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="contained" disabled={busy || !totals.ok_count} onClick={() => onConfirm([...forget])}
          data-testid="cpor-matched-confirm">
          Set {count(totals.rows, 'row')} back to open
        </Button>
      </DialogActions>
    </Dialog>
  );
}
