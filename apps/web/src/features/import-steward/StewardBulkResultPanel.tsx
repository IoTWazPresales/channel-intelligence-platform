'use client';

import { Alert, Button, Stack, Typography } from '@mui/material';
import type { ReactNode } from 'react';

export type StewardBulkResultRow = {
  key: string;
  name: string;
  /** Null when it was done. */
  problem: string | null;
  detail?: string | null;
  /** What a person can do about a problem, for example map to the record that already exists. */
  action?: { label: string; onClick: () => void; disabled?: boolean } | null;
};

/** The result per name of one bulk action. What was not done comes first and stays readable until closed. */
export function StewardBulkResultPanel({
  title,
  rows,
  onClose,
  actionForAll,
  testId,
}: {
  title: string;
  rows: StewardBulkResultRow[];
  onClose: () => void;
  actionForAll?: ReactNode;
  testId: string;
}) {
  const open = rows.filter((r) => r.problem != null);
  const done = rows.filter((r) => r.problem == null);
  const noted = done.filter((r) => r.detail);
  return (
    <Alert
      severity={open.length ? 'warning' : 'success'}
      onClose={onClose}
      data-testid={testId}
      sx={{ '& .MuiAlert-message': { minWidth: 0, flex: 1 } }}
    >
      <Typography variant="body2" sx={{ fontWeight: 600 }}>{title}</Typography>
      {open.length ? (
        <Stack component="ul" spacing={0.5} sx={{ m: 0, mt: 0.5, pl: 2, maxHeight: 280, overflowY: 'auto' }}>
          {open.map((r) => (
            <Typography key={r.key} component="li" variant="body2" sx={{ overflowWrap: 'anywhere' }}>
              <strong>{r.name}</strong>: {r.problem}{' '}
              {r.action ? (
                <Button size="small" sx={{ py: 0 }} disabled={r.action.disabled} onClick={r.action.onClick}>
                  {r.action.label}
                </Button>
              ) : null}
            </Typography>
          ))}
        </Stack>
      ) : null}
      {actionForAll}
      {done.length ? (
        <details open={noted.length > 0}>
          <summary>Done ({done.length})</summary>
          <Stack component="ul" sx={{ m: 0, pl: 2, maxHeight: 280, overflowY: 'auto' }}>
            {done.map((r) => (
              <Typography key={r.key} component="li" variant="body2" sx={{ overflowWrap: 'anywhere' }}>
                {r.name}{r.detail ? `: ${r.detail}` : ''}
              </Typography>
            ))}
          </Stack>
        </details>
      ) : null}
    </Alert>
  );
}
