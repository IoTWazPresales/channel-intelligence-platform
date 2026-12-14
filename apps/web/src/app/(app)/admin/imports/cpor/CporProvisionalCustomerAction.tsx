'use client';

import { useState } from 'react';
import { Alert, Button, Dialog, DialogActions, DialogContent, DialogTitle, Typography } from '@mui/material';
import { useMutation } from '@tanstack/react-query';

import { StewardPendingButton } from '@/features/import-steward/StewardPendingButton';
import { useStewardWriteAccess } from '@/features/shell/stewardAccess';
import { apiPost, safeDisplayError } from '@/lib/api';

type Props = {
  importJobId: number;
  tokens: string[];
  disabled: boolean;
  onSuccess: () => void;
};

export function CporProvisionalCustomerAction({ importJobId, tokens, disabled, onSuccess }: Props) {
  const access = useStewardWriteAccess();
  const [preview, setPreview] = useState<{ job: number; names: string[] } | null>(null);
  const create = useMutation({
    mutationFn: ({ job, names }: NonNullable<typeof preview>) =>
      apiPost(`/api/v1/cpor/historical-import/jobs/${job}/provisional-customers`, {
        tokens: names,
        confirm: true,
      }),
    onSuccess: () => {
      setPreview(null);
      onSuccess();
    },
  });
  if (!access.known || !access.allowed) return null;
  const names = [...new Set(tokens)];
  const close = () => {
    if (create.isPending) return;
    create.reset();
    setPreview(null);
  };
  const changed = preview?.job !== importJobId || JSON.stringify(preview.names) !== JSON.stringify(names);
  return (
    <>
      <Button
        size="small"
        disabled={disabled || !names.length || names.length > 100 || create.isPending}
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
          {create.isError && <Alert severity="error">{safeDisplayError(create.error)}</Alert>}
        </DialogContent>
        <DialogActions>
          <Button disabled={create.isPending} onClick={close}>Cancel</Button>
          <StewardPendingButton
            variant="contained"
            pending={create.isPending}
            pendingLabel="Creating…"
            disabled={disabled || changed}
            onClick={() => preview && create.mutate(preview)}
          >
            Create and map
          </StewardPendingButton>
        </DialogActions>
      </Dialog>
    </>
  );
}
