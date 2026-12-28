'use client';

import { useState } from 'react';
import { Alert, Button, Dialog, DialogActions, DialogContent, DialogTitle, Typography } from '@mui/material';

import { useStewardWriteAccess } from '@/features/shell/stewardAccess';
import { apiPost } from '@/lib/api';

type Props = {
  importJobId: number;
  tokens: string[];
  disabled: boolean;
  /** Runs the save. The dialog closes at once; the list shows the names as being saved. */
  onSave: (names: string[], save: () => Promise<unknown>) => void;
};

export function CporProvisionalCustomerAction({ importJobId, tokens, disabled, onSave }: Props) {
  const access = useStewardWriteAccess();
  const [preview, setPreview] = useState<{ job: number; names: string[] } | null>(null);
  if (!access.known || !access.allowed) return null;
  const names = [...new Set(tokens)];
  const close = () => setPreview(null);
  const create = ({ job, names: confirmed }: NonNullable<typeof preview>) => {
    setPreview(null);
    onSave(confirmed, () =>
      apiPost(`/api/v1/cpor/historical-import/jobs/${job}/provisional-customers`, {
        tokens: confirmed,
        confirm: true,
      })
    );
  };
  const changed = preview?.job !== importJobId || JSON.stringify(preview.names) !== JSON.stringify(names);
  return (
    <>
      <Button
        size="small"
        disabled={disabled || !names.length || names.length > 100}
        onClick={() => setPreview({ job: importJobId, names })}
      >
        {names.length > 100 ? 'Select up to 100 customers' :
          names.length > 1 ? `Add ${names.length} provisional customers` : 'Add provisional customer'}
      </Button>
      <Dialog open={Boolean(preview)} onClose={close} maxWidth="sm" fullWidth>
        <DialogTitle>Confirm provisional customers</DialogTitle>
        <DialogContent dividers>
          <Typography>
            Create one unverified customer per name, map its open rows and save an approved alias
            for future imports from this source. For existing customers, cancel and map instead.
          </Typography>
          <ul>{preview?.names.map((name) => <li key={name}>{name}</li>)}</ul>
          {preview && changed && <Alert severity="warning">Selection changed. Close and review again.</Alert>}
        </DialogContent>
        <DialogActions>
          <Button onClick={close}>Cancel</Button>
          <Button
            variant="contained"
            disabled={disabled || changed}
            onClick={() => preview && create(preview)}
          >
            Create and map
          </Button>
        </DialogActions>
      </Dialog>
    </>
  );
}
