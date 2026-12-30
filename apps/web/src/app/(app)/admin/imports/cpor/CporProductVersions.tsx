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
import { useState } from 'react';

import { confidenceBandColor, confidenceBandLabel } from '@/features/import-steward/confidenceBand';
import { StewardPendingButton } from '@/features/import-steward/StewardPendingButton';
import { safeDisplayError } from '@/lib/api';

import {
  chooseCporProductVersions,
  undoCporProductVersions,
} from './cporHistoricalImportApi';
import type {
  CporHistoricalSummary,
  CporRemainingVersions,
  CporVersionGroup,
  CporVersionLevel,
} from './cporHistoricalSteward.config';

export const LEVELS: CporVersionLevel[] = ['high', 'medium', 'low'];

export const count = (n: number, one: string) => `${n.toLocaleString('en-GB')} ${one}${n === 1 ? '' : 's'}`;

export function formatDay(iso: string | null | undefined): string {
  if (!iso) return 'no date';
  return new Date(`${iso}T00:00:00Z`).toLocaleDateString('en-GB', {
    day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC',
  });
}

export function versionGroupDetail(g: Pick<CporVersionGroup, 'row_count' | 'case_codes' | 'from' | 'to'>): string {
  return `${count(g.row_count, 'row')} · ${count(g.case_codes.length, 'case')} · ${formatDay(g.from)} to ${formatDay(g.to)}`;
}

export function LevelChip({ level }: { level: CporVersionLevel }) {
  return (
    <Chip size="small" variant="outlined" color={confidenceBandColor(level)}
      label={level === 'low' ? 'No suggestion' : confidenceBandLabel(level)} />
  );
}

export type MatchedRows = Pick<CporVersionGroup, 'token' | 'row_count'>;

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
  /** Called with the rows that were matched per name, or none after an undo or a refused confirm. */
  onChanged: (matched?: MatchedRows[]) => void;
}) {
  const [open, setOpen] = useState(false);
  const [undoing, setUndoing] = useState<string | null>(null);
  const [message, setMessage] = useState<{ severity: 'success' | 'error'; text: string } | null>(null);
  const medium = summary.medium_versions ?? [];
  const remaining = summary.remaining_versions ?? [];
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
                disabled={busy || !(medium.length + remaining.length)}
                onClick={() => setOpen(true)}
                data-testid="cpor-version-review-medium"
              >
                Review medium ({count(medium.length, 'group')})
                {remaining.length ? ` and remaining rows (${count(remaining.length, 'name')})` : ''}
              </Button>
            </Stack>
            <Typography variant="caption" color="text.secondary">
              The version is chosen per customer, distributor and promotion dates, from units sold, in stock and
              shipped up to the end of the promotion. When a case names a distributor, what that distributor received is
              suggested first. High is part of Apply all ready. Medium is ticked for you to confirm. Low has no suggestion: choose a version for those rows in the same review, or open Map on a name.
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
          remaining={remaining}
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
  remaining,
  revision,
  busy,
  onClose,
  onRefused,
  onDone,
}: {
  importJobId: number;
  groups: CporVersionGroup[];
  remaining: CporRemainingVersions[];
  revision?: string;
  busy: boolean;
  onClose: () => void;
  onRefused: () => void;
  onDone: (updated: number, matched: MatchedRows[]) => void;
}) {
  const [unticked, setUnticked] = useState<Set<number>>(() => new Set());
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  /** Remaining rows start unticked: nothing speaks for a version here. */
  const [alsoTicked, setAlsoTicked] = useState<ReadonlySet<number>>(() => new Set());
  const [picked, setPicked] = useState<Record<number, number>>({});
  const ticked = groups.filter((g) => !unticked.has(g.id));
  const versionOf = (g: CporRemainingVersions) => picked[g.id] ?? g.product_id;
  const pickable = remaining.filter((g) => versionOf(g) != null);
  const rest = pickable.filter((g) => alsoTicked.has(g.id));
  const chosen = [...ticked, ...rest];
  const rows = chosen.reduce((n, g) => n + g.row_count, 0);

  const confirm = async () => {
    setPending(true);
    setError(null);
    try {
      const { updated } = await chooseCporProductVersions({
        jobId: importJobId,
        choices: [
          ...ticked.map((g) => ({ token: g.token, product_id: g.product_id!, line_ids: g.line_ids })),
          ...rest.map((g) => ({ token: g.token, product_id: versionOf(g)!, line_ids: g.line_ids, other_rows: 0 })),
        ],
        revision,
      });
      onDone(updated, chosen);
    } catch (e) {
      setError(safeDisplayError(e));
      onRefused();
    } finally {
      setPending(false);
    }
  };

  return (
    <Dialog open onClose={() => !pending && onClose()} maxWidth="md" fullWidth data-testid="cpor-version-dialog">
      <DialogTitle>{remaining.length ? 'Review medium suggestions and remaining rows' : 'Review medium suggestions'}</DialogTitle>
      <DialogContent dividers>
        {groups.length ? <>
        <Typography variant="body2" sx={{ mb: 1 }}>
          All are ticked. Untick what you doubt; it stays open, and Map on that name shows every row with its own
          reason. A name with several versions has one line per version. Suggestions from past sales alone were right
          about 8 in 10 times when checked against sales with a barcode (Dec 2026), so look for any you know to be
          wrong. This updates staged rows only. Cases are applied separately.
        </Typography>
        <Button
          size="small"
          disabled={pending}
          onClick={() => setUnticked(ticked.length ? new Set(groups.map((g) => g.id)) : new Set())}
        >
          {ticked.length ? 'Untick all' : 'Tick all'}
        </Button>
        </> : null}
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
        {remaining.length ? (
          <Box sx={{ borderTop: groups.length ? 2 : 0, borderColor: 'divider', pt: groups.length ? 2 : 0 }} data-testid="cpor-version-remaining">
            <Typography variant="subtitle2">
              Remaining rows without a clear history ({count(remaining.reduce((n, g) => n + g.row_count, 0), 'row')} of{' '}
              {count(remaining.length, 'name')})
            </Typography>
            <Typography variant="body2" sx={{ mb: 1 }}>
              None are ticked. The version suggested most often for the other rows of the name is chosen where there is
              one. Rows that already have a version do not change.
            </Typography>
            <Button
              size="small"
              disabled={pending || !pickable.length}
              onClick={() => setAlsoTicked(rest.length ? new Set() : new Set(pickable.map((g) => g.id)))}
              data-testid="cpor-version-remaining-all"
            >
              {rest.length ? 'Untick all remaining' : `Tick all with a version (${pickable.length})`}
            </Button>
            {remaining.map((g) => (
              <Stack key={g.id} direction="row" alignItems="flex-start" sx={{ borderTop: 1, borderColor: 'divider', py: 1 }}>
                <Checkbox
                  size="small"
                  checked={rest.includes(g)}
                  disabled={pending || versionOf(g) == null}
                  inputProps={{ 'aria-label': `Confirm the remaining rows of ${g.token}, ${count(g.row_count, 'row')}` }}
                  onChange={(_, on) => setAlsoTicked((prev) => {
                    const next = new Set(prev);
                    if (on) next.add(g.id);
                    else next.delete(g.id);
                    return next;
                  })}
                />
                <Stack spacing={0.75} sx={{ minWidth: 0, flexGrow: 1, overflowWrap: 'anywhere' }}>
                  <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap alignItems="center">
                    <Typography variant="body2">{g.token}</Typography>
                    <Chip size="small" variant="outlined" label="No clear history" />
                  </Stack>
                  <Typography variant="caption" color="text.secondary">{versionGroupDetail(g)}</Typography>
                  <TextField
                    select
                    size="small"
                    fullWidth
                    label="Version"
                    value={versionOf(g) ?? ''}
                    disabled={pending}
                    onChange={(e) => setPicked((prev) => ({ ...prev, [g.id]: Number(e.target.value) }))}
                    SelectProps={{ SelectDisplayProps: { 'data-testid': `cpor-version-remaining-pick-${g.id}` } as object }}
                  >
                    {g.products.map((p) => (
                      <MenuItem key={p.product_id} value={p.product_id} sx={{ whiteSpace: 'normal' }}>
                        {p.label}{p.rows + p.saved_rows ? ` (${count(p.rows + p.saved_rows, 'other row')})` : ''}
                      </MenuItem>
                    ))}
                  </TextField>
                </Stack>
              </Stack>
            ))}
          </Box>
        ) : null}
      </DialogContent>
      {error ? <Alert severity="error">{error}</Alert> : null}
      <DialogActions>
        <Button disabled={pending} onClick={onClose}>Cancel</Button>
        <StewardPendingButton
          variant="contained"
          pending={pending}
          pendingLabel="Matching…"
          disabled={busy || !chosen.length}
          onClick={() => void confirm()}
          data-testid="cpor-version-confirm-medium"
        >
          Confirm {count(rows, 'row')}
        </StewardPendingButton>
      </DialogActions>
    </Dialog>
  );
}
