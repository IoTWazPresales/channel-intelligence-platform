'use client';

import {
  Alert,
  Box,
  Button,
  Checkbox,
  Chip,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  MenuItem,
  Stack,
  TextField,
  Typography,
} from '@mui/material';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { useMemo, useState } from 'react';

import { confidenceBandColor, confidenceBandLabel } from '@/features/import-steward/confidenceBand';
import { StewardPendingButton } from '@/features/import-steward/StewardPendingButton';
import { safeDisplayError } from '@/lib/api';

import {
  chooseCporProductVersions,
  fetchCporProductVersions,
  undoCporProductVersions,
} from './cporHistoricalImportApi';
import {
  CPOR_HISTORICAL_STEWARD_CONFIG,
  type CporCandidateSuggestion,
  type CporHistoricalSummary,
  type CporVersionGroup,
  type CporVersionLevel,
} from './cporHistoricalSteward.config';

const LEVELS: CporVersionLevel[] = ['high', 'medium', 'low'];

const count = (n: number, one: string) => `${n.toLocaleString('en-GB')} ${one}${n === 1 ? '' : 's'}`;

export function formatDay(iso: string | null | undefined): string {
  if (!iso) return 'no date';
  return new Date(`${iso}T00:00:00Z`).toLocaleDateString('en-GB', {
    day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC',
  });
}

export function versionGroupDetail(g: Pick<CporVersionGroup, 'row_count' | 'case_codes' | 'from' | 'to'>): string {
  return `${count(g.row_count, 'row')} · ${count(g.case_codes.length, 'case')} · ${formatDay(g.from)} to ${formatDay(g.to)}`;
}

function LevelChip({ level }: { level: CporVersionLevel }) {
  return <Chip size="small" variant="outlined" color={confidenceBandColor(level)} label={confidenceBandLabel(level)} />;
}

/** Rows at each level, the bulk confirm for medium, and undo for what was applied automatically. */
export function CporVersionBar({
  importJobId,
  summary,
  busy,
  onChanged,
}: {
  importJobId: number;
  summary: CporHistoricalSummary;
  busy: boolean;
  /** Called with the groups that were matched, or none after an undo or a refused confirm. */
  onChanged: (matched?: CporVersionGroup[]) => void;
}) {
  const [open, setOpen] = useState(false);
  const [undoing, setUndoing] = useState<string | null>(null);
  const [message, setMessage] = useState<{ severity: 'success' | 'error'; text: string } | null>(null);
  const medium = summary.medium_versions ?? [];
  const levels = summary.version_levels;
  const batches = summary.automatic_versions ?? [];
  const total = levels ? LEVELS.reduce((n, l) => n + levels[l].rows, 0) : 0;
  if (!total && !batches.length && !message) return null;

  const undo = async (batch: string) => {
    setUndoing(batch);
    try {
      const { undone } = await undoCporProductVersions({ jobId: importJobId, batch });
      setMessage({ severity: 'success', text: `${count(undone, 'row')} set back to open.` });
      onChanged();
    } catch (e) {
      setMessage({ severity: 'error', text: safeDisplayError(e) });
    } finally {
      setUndoing(null);
    }
  };

  return (
    <Box sx={{ border: 1, borderColor: 'divider', borderRadius: 1, p: 1.5 }} data-testid="cpor-version-bar">
      <Stack spacing={1}>
        {total && levels ? (
          <>
            <Typography variant="subtitle2">Names that several products share</Typography>
            <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap alignItems="center">
              {LEVELS.map((level) => (
                <Chip
                  key={level}
                  size="small"
                  variant="outlined"
                  color={confidenceBandColor(level)}
                  label={`${confidenceBandLabel(level)}: ${count(levels[level].rows, 'row')} in ${count(levels[level].cases, 'case')}`}
                  data-testid={`cpor-version-level-${level}`}
                />
              ))}
              <Button
                size="small"
                variant="outlined"
                disabled={busy || !medium.length}
                onClick={() => setOpen(true)}
                data-testid="cpor-version-review-medium"
              >
                Review medium ({count(medium.length, 'group')})
              </Button>
            </Stack>
            <Typography variant="caption" color="text.secondary">
              The version is chosen per customer, distributor and promotion dates, from units sold, in stock and
              shipped up to the end of the promotion. High is part of Apply all ready. Medium is ticked for you to
              confirm. Open Map on a name to choose the low rows.
            </Typography>
          </>
        ) : null}
        {batches.map((b) => (
          <Stack key={b.batch} direction="row" spacing={1} flexWrap="wrap" useFlexGap alignItems="center">
            <Typography variant="body2">
              {count(b.rows, 'row')} matched automatically on{' '}
              {new Date(b.at).toLocaleString('en-GB', { dateStyle: 'medium', timeStyle: 'short' })}
            </Typography>
            <StewardPendingButton
              size="small"
              pending={undoing === b.batch}
              pendingLabel="Undoing…"
              disabled={busy || undoing != null}
              onClick={() => void undo(b.batch)}
              data-testid={`cpor-version-undo-${b.batch}`}
            >
              Undo these
            </StewardPendingButton>
          </Stack>
        ))}
        {message ? (
          <Alert severity={message.severity} onClose={() => setMessage(null)}>{message.text}</Alert>
        ) : null}
      </Stack>
      {open ? (
        <MediumDialog
          importJobId={importJobId}
          groups={medium}
          revision={summary.revision}
          busy={busy}
          onRefused={() => onChanged()}
          onClose={() => setOpen(false)}
          onDone={(updated, matched) => {
            setOpen(false);
            setMessage({ severity: 'success', text: `${count(updated, 'row')} matched.` });
            onChanged(matched);
          }}
        />
      ) : null}
    </Box>
  );
}

function MediumDialog({
  importJobId,
  groups,
  revision,
  busy,
  onClose,
  onRefused,
  onDone,
}: {
  importJobId: number;
  groups: CporVersionGroup[];
  revision?: string;
  busy: boolean;
  onClose: () => void;
  onRefused: () => void;
  onDone: (updated: number, matched: CporVersionGroup[]) => void;
}) {
  const [unticked, setUnticked] = useState<Set<number>>(() => new Set());
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const ticked = groups.filter((g) => !unticked.has(g.id));
  const rows = ticked.reduce((n, g) => n + g.row_count, 0);

  const confirm = async () => {
    setPending(true);
    setError(null);
    try {
      const { updated } = await chooseCporProductVersions({
        jobId: importJobId,
        choices: ticked.map((g) => ({ token: g.token, product_id: g.product_id!, line_ids: g.line_ids })),
        revision,
      });
      onDone(updated, ticked);
    } catch (e) {
      setError(safeDisplayError(e));
      onRefused();
    } finally {
      setPending(false);
    }
  };

  return (
    <Dialog open onClose={() => !pending && onClose()} maxWidth="md" fullWidth data-testid="cpor-version-dialog">
      <DialogTitle>Review medium suggestions</DialogTitle>
      <DialogContent dividers>
        <Typography variant="body2" sx={{ mb: 1 }}>
          All are ticked. Untick what you doubt; it stays open, and Map on that name shows every row with its own
          reason. Checked against past sales with a barcode (Dec 2026), about 8 in 10 suggestions like these were
          right, so look for any you know to be wrong. This updates staged rows only. Cases are applied separately.
        </Typography>
        <Button
          size="small"
          disabled={pending}
          onClick={() => setUnticked(ticked.length ? new Set(groups.map((g) => g.id)) : new Set())}
        >
          {ticked.length ? 'Untick all' : 'Tick all'}
        </Button>
        {groups.map((g) => (
          <Stack
            key={g.id}
            direction="row"
            alignItems="flex-start"
            sx={{ borderTop: 1, borderColor: 'divider', py: 1 }}
          >
            <Checkbox
              size="small"
              checked={!unticked.has(g.id)}
              disabled={pending}
              inputProps={{ 'aria-label': `Confirm ${g.token} as ${g.label ?? ''}, ${count(g.row_count, 'row')}` }}
              onChange={(_, on) => setUnticked((prev) => {
                const next = new Set(prev);
                if (on) next.delete(g.id);
                else next.add(g.id);
                return next;
              })}
            />
            <Box sx={{ minWidth: 0, overflowWrap: 'anywhere' }}>
              <Typography variant="body2">{g.token} → <strong>{g.label}</strong></Typography>
              <Typography variant="caption" color="text.secondary" component="div">{versionGroupDetail(g)}</Typography>
              <Typography variant="caption" color="text.secondary" component="div">
                {g.reason_count > 1 ? 'Most rows: ' : ''}{g.reason}
              </Typography>
            </Box>
          </Stack>
        ))}
      </DialogContent>
      {error ? <Alert severity="error">{error}</Alert> : null}
      <DialogActions>
        <Button disabled={pending} onClick={onClose}>Cancel</Button>
        <StewardPendingButton
          variant="contained"
          pending={pending}
          pendingLabel="Matching…"
          disabled={busy || !ticked.length}
          onClick={() => void confirm()}
          data-testid="cpor-version-confirm-medium"
        >
          Confirm {count(rows, 'row')}
        </StewardPendingButton>
      </DialogActions>
    </Dialog>
  );
}

/** Every open row of one shared name with its own reason and a version to pick. Low rows come first. */
export function CporVersionChoices({
  importJobId,
  token,
  versions,
  listReadAt = 0,
  busy,
  onSave,
}: {
  importJobId: number;
  token: string;
  versions: CporCandidateSuggestion[];
  /** When the list was read: a new list can mean new versions here. */
  listReadAt?: number;
  busy: boolean;
  /** Runs the save. ``whole``: no row of the name stays open. */
  onSave: (whole: boolean, save: () => Promise<unknown>) => void;
}) {
  const [picked, setPicked] = useState<Record<number, number>>({});
  const query = useQuery({
    queryKey: [...CPOR_HISTORICAL_STEWARD_CONFIG.candidatesRootQueryKey(importJobId), 'versions', token, listReadAt],
    queryFn: ({ signal }) => fetchCporProductVersions(importJobId, token, signal),
    refetchOnWindowFocus: false,
    placeholderData: keepPreviousData,
  });
  const entries = useMemo(
    () => [...(query.data?.rows ?? [])].sort((a, b) => LEVELS.indexOf(b.level) - LEVELS.indexOf(a.level)),
    [query.data]
  );
  const chosen = entries.filter((e) => picked[e.key]);
  const rows = chosen.reduce((n, e) => n + e.row_count, 0);

  const save = () => {
    const byVersion = new Map<number, number[]>();
    for (const e of chosen) {
      byVersion.set(picked[e.key]!, [...(byVersion.get(picked[e.key]!) ?? []), ...e.line_ids]);
    }
    onSave(chosen.length === entries.length, () =>
      chooseCporProductVersions({
        jobId: importJobId,
        choices: [...byVersion].map(([product_id, line_ids]) => ({ token, product_id, line_ids })),
      })
    );
  };

  return (
    <Stack spacing={1} data-testid="cpor-version-choices">
      <Typography variant="subtitle2">Version per customer and period</Typography>
      {query.isLoading ? <Typography variant="body2">Reading sales, stock and shipments…</Typography> : null}
      {query.isError ? <Alert severity="error">{safeDisplayError(query.error)}</Alert> : null}
      {entries.length ? (
        <Box sx={{ maxHeight: 420, overflowY: 'auto', border: 1, borderColor: 'divider', borderRadius: 1 }}>
          {entries.map((e) => (
            <Stack key={e.key} spacing={0.75} sx={{ p: 1.25, borderBottom: 1, borderColor: 'divider', overflowWrap: 'anywhere' }}>
              <Stack direction="row" spacing={1} alignItems="center" justifyContent="space-between">
                <Typography variant="body2" sx={{ fontWeight: 600, minWidth: 0 }}>
                  {e.customer || 'No customer'}{e.customer_matched ? '' : ' (not matched)'}
                </Typography>
                <LevelChip level={e.level} />
              </Stack>
              <Typography variant="caption" color="text.secondary">
                {e.distributor || 'No distributor'}{e.distributor_matched ? '' : ' (not matched)'} ·{' '}
                {formatDay(e.start)} to {formatDay(e.end)} · {count(e.row_count, 'row')}
              </Typography>
              <Typography variant="body2">{e.reason}</Typography>
              <TextField
                select
                size="small"
                fullWidth
                label="Version"
                value={picked[e.key] ?? ''}
                disabled={busy}
                onChange={(ev) => setPicked((p) => ({ ...p, [e.key]: Number(ev.target.value) }))}
                SelectProps={{ SelectDisplayProps: { 'data-testid': `cpor-version-pick-${e.key}` } as object }}
              >
                {versions.map((v) => (
                  <MenuItem key={v.dim_id} value={v.dim_id} sx={{ whiteSpace: 'normal' }}>
                    {v.label}{v.dim_id === e.product_id ? ' (suggested)' : ''}
                  </MenuItem>
                ))}
              </TextField>
            </Stack>
          ))}
        </Box>
      ) : null}
      <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap>
        <Button
          size="small"
          disabled={busy || !entries.some((e) => e.product_id && e.level !== 'low')}
          onClick={() => setPicked((p) => ({
            ...Object.fromEntries(entries.filter((e) => e.product_id && e.level !== 'low').map((e) => [e.key, e.product_id!])),
            ...p,
          }))}
        >
          Fill in suggestions
        </Button>
        <Button
          size="small"
          variant="contained"
          disabled={busy || !chosen.length}
          onClick={save}
          data-testid="cpor-version-save"
        >
          Save {count(rows, 'row')}
        </Button>
      </Stack>
    </Stack>
  );
}
