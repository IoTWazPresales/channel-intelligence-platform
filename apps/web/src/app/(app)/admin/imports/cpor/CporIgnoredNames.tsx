'use client';

import {
  Box,
  Button,
  Checkbox,
  Paper,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableRow,
  Typography,
} from '@mui/material';
import { useState } from 'react';

import { CporBulkActions, formatCporAmounts, formatCporNumber, type CporBulkRun } from './CporBulkActions';
import type { CporIgnoredName } from './cporHistoricalSteward.config';
import { useCporImporter } from './cporImporter';

export const ignoredKey = (n: { entity: string; token: string }) => `ignored:${n.entity}:${n.token.trim()}`;

const KIND: Record<string, string> = { product: 'Product', customer: 'Customer', distributor: 'Distributor', case: 'Case' };

/** The names a person left out of this import, to bring one or several back. */
export function CporIgnoredNames({
  importJobId,
  names,
  busy,
  mayCreate,
  lockLabel,
  onRun,
}: {
  importJobId: number;
  names: CporIgnoredName[];
  busy: boolean;
  mayCreate: boolean;
  lockLabel: (key: string) => string | null;
  onRun: (run: CporBulkRun) => void;
}) {
  const { payments } = useCporImporter();
  const [open, setOpen] = useState(false);
  const [ticked, setTicked] = useState<number[]>([]);
  const [asking, setAsking] = useState<CporIgnoredName[] | null>(null);
  if (!names.length) return null;
  const free = names.filter((n) => lockLabel(ignoredKey(n)) == null);
  const chosen = free.filter((n) => ticked.includes(n.id));
  const all = free.length > 0 && chosen.length === free.length;
  return (
    <Paper variant="outlined" sx={{ p: 1.5 }} data-testid="cpor-ignored-names">
      <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
        <Typography variant="subtitle2">Ignored names ({names.length})</Typography>
        <Typography variant="caption" color="text.secondary">
          Their rows are left out of this import, also after validating again.
        </Typography>
        <Box sx={{ flexGrow: 1 }} />
        {open ? (
          <Button
            size="small"
            variant="outlined"
            disabled={busy || !chosen.length}
            onClick={() => setAsking(chosen)}
            data-testid="cpor-ignored-restore-selected"
          >
            Bring back selected ({chosen.length})
          </Button>
        ) : null}
        <Button size="small" onClick={() => setOpen(!open)} aria-expanded={open} data-testid="cpor-ignored-toggle">
          {open ? 'Hide' : 'Show'}
        </Button>
      </Stack>
      {open ? (
        <Box sx={{ overflowX: 'auto', maxHeight: 320, overflowY: 'auto', mt: 1 }}>
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell padding="checkbox">
                  <Checkbox
                    size="small"
                    checked={all}
                    indeterminate={chosen.length > 0 && !all}
                    onChange={() => setTicked(all ? [] : free.map((n) => n.id))}
                    inputProps={{ 'aria-label': 'Select all ignored names' }}
                  />
                </TableCell>
                <TableCell>Name</TableCell>
                <TableCell>Actions</TableCell>
                <TableCell>Type</TableCell>
                <TableCell align="right">Rows</TableCell>
                <TableCell align="right">Cases</TableCell>
                {(payments ? ['Amount'] : ['Units', 'Support']).map((h) => <TableCell key={h} align="right">{h}</TableCell>)}
                <TableCell>Ignored by</TableCell>
                <TableCell>Notes</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {names.map((n) => {
                const lock = lockLabel(ignoredKey(n));
                return (
                  <TableRow key={n.id} sx={lock ? { opacity: 0.5 } : undefined}>
                    <TableCell padding="checkbox">
                      <Checkbox
                        size="small"
                        disabled={lock != null}
                        checked={ticked.includes(n.id)}
                        onChange={() => setTicked((prev) =>
                          prev.includes(n.id) ? prev.filter((id) => id !== n.id) : [...prev, n.id])}
                        inputProps={{ 'aria-label': `Select ${n.token}` }}
                      />
                    </TableCell>
                    <TableCell sx={{ overflowWrap: 'anywhere', minWidth: 120 }}>{n.token}</TableCell>
                    <TableCell>
                      <Button
                        size="small"
                        sx={{ whiteSpace: 'nowrap' }}
                        disabled={busy || lock != null}
                        onClick={() => setAsking([n])}
                        data-testid={`cpor-ignored-restore-${n.id}`}
                      >
                        {lock ?? 'Bring back'}
                      </Button>
                    </TableCell>
                    <TableCell>{KIND[n.entity] ?? n.entity}</TableCell>
                    <TableCell align="right">{formatCporNumber(n.row_count)}</TableCell>
                    <TableCell align="right">{formatCporNumber(n.case_count)}</TableCell>
                    {(payments
                      ? [formatCporAmounts(n.amounts)]
                      : [formatCporNumber(n.total_units), formatCporNumber(n.total_support)]
                    ).map((v, i) => <TableCell key={i} align="right">{v}</TableCell>)}
                    <TableCell>{[n.by, n.at?.slice(0, 10)].filter(Boolean).join(', ') || 'Not recorded'}</TableCell>
                    <TableCell sx={{ overflowWrap: 'anywhere' }}>{n.notes ?? ''}</TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </Box>
      ) : null}
      {asking ? (
        <CporBulkActions
          key={asking.map((n) => n.id).join()}
          importJobId={importJobId}
          entity={null}
          rows={asking}
          actions={['restore']}
          initialAction="restore"
          mayCreate={mayCreate}
          previewAtOnce
          onRun={(run) => {
            setTicked([]);
            onRun(run);
          }}
          onClose={() => setAsking(null)}
        />
      ) : null}
    </Paper>
  );
}
