'use client';

import { Alert, Box, Button, Checkbox, FormControlLabel, Stack, TextField, Typography } from '@mui/material';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';

import { useCurrentUser } from '@/features/shell/useCurrentUser';
import { Panel } from '@/features/workbench-ui/Panel';
import { apiGet, apiPut } from '@/lib/api';

import {
  ATTRIBUTE_ROWS, COMPARABILITY_KEY, type ComparabilityForm, comparabilityPayload, formFromSaved,
} from './comparabilityForm';

export function ComparabilitySettingsPanel() {
  const me = useCurrentUser();
  const canEdit = me.data?.role === 'admin' || me.data?.role === 'steward';
  return canEdit ? <ComparabilitySettings /> : null;
}

function ComparabilitySettings() {
  const queryClient = useQueryClient();
  const settings = useQuery({
    queryKey: ['tenant-settings'],
    queryFn: ({ signal }) => apiGet<{ settings: Record<string, unknown> }>('/api/v1/tenant-settings', { signal }),
    retry: false,
  });
  const saved = settings.data?.settings?.[COMPARABILITY_KEY];
  return (
    <Box id="comparability" sx={{ scrollMarginTop: 80 }} data-testid="comparability-settings">
      <Panel
        title="Competition comparability"
        subtitle="Nothing is stored until you save. Weights, thresholds, and class corrections are yours to enter."
      >
        {settings.isPending ? <Typography variant="body2">Loading comparability…</Typography> : null}
        {settings.isError ? (
          <Alert severity="error" action={<Button color="inherit" onClick={() => void settings.refetch()}>Retry</Button>}>
            Comparability settings could not be loaded.
          </Alert>
        ) : settings.data ? (
          <ComparabilityFormFields
            key={saved == null ? 'empty' : 'saved'}
            initial={saved}
            onSaved={() => void queryClient.invalidateQueries({ queryKey: ['tenant-settings'] })}
          />
        ) : null}
      </Panel>
    </Box>
  );
}

function ComparabilityFormFields({ initial, onSaved }: { initial: unknown; onSaved: () => void }) {
  const [form, setForm] = useState<ComparabilityForm>(() => formFromSaved(initial));
  const [error, setError] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: (value: unknown) => apiPut(`/api/v1/tenant-settings/${encodeURIComponent(COMPARABILITY_KEY)}`, { value }),
    onSuccess: () => {
      setError(null);
      onSaved();
    },
    onError: (err: unknown) => setError(err instanceof Error ? err.message : 'Save failed'),
  });
  const stored = initial != null;
  return (
    <Stack spacing={2} data-testid="comparability-form">
      {stored ? (
        <Alert severity="info">A comparability config is already saved for this tenant. Saving replaces it.</Alert>
      ) : (
        <Alert severity="info">No comparability config is saved. Discover stays off until you save one.</Alert>
      )}
      {ATTRIBUTE_ROWS.map((row) => (
        <Stack key={row.key} direction="row" spacing={2} alignItems="center" useFlexGap flexWrap="wrap">
          <TextField
            label={`${row.label} weight`}
            value={form.weights[row.key]}
            onChange={(event) => setForm((prev) => ({ ...prev, weights: { ...prev.weights, [row.key]: event.target.value } }))}
            size="small"
            sx={{ width: 180 }}
          />
          <FormControlLabel
            control={
              <Checkbox
                checked={form.required[row.key]}
                onChange={(event) => setForm((prev) => ({ ...prev, required: { ...prev.required, [row.key]: event.target.checked } }))}
              />
            }
            label={`${row.label} required`}
          />
          {row.key === 'ram_gb' || row.key === 'storage_gb' || row.key === 'screen_inches' ? (
            <TextField
              label={`${row.label} tolerance`}
              value={form.tolerances[row.key]}
              onChange={(event) => {
                const key = row.key as 'ram_gb' | 'storage_gb' | 'screen_inches';
                setForm((prev) => ({ ...prev, tolerances: { ...prev.tolerances, [key]: event.target.value } }));
              }}
              size="small"
              sx={{ width: 180 }}
            />
          ) : null}
        </Stack>
      ))}
      <Stack direction="row" spacing={2} useFlexGap flexWrap="wrap">
        <TextField label="Price band percent" value={form.tolerancePct} onChange={(event) => setForm((prev) => ({ ...prev, tolerancePct: event.target.value }))} size="small" />
        <TextField label="Price band currency" value={form.currency} onChange={(event) => setForm((prev) => ({ ...prev, currency: event.target.value }))} size="small" />
        <TextField label="Auto-approve at or above" value={form.autoMin} onChange={(event) => setForm((prev) => ({ ...prev, autoMin: event.target.value }))} size="small" />
        <TextField label="Review at or above" value={form.reviewMin} onChange={(event) => setForm((prev) => ({ ...prev, reviewMin: event.target.value }))} size="small" />
      </Stack>
      <TextField
        label="Class corrections"
        value={form.corrections}
        onChange={(event) => setForm((prev) => ({ ...prev, corrections: event.target.value }))}
        multiline
        minRows={2}
        placeholder="spec string = class id"
        helperText="Optional. One correction per line. A correction replaces the generic class id for that exact spec."
      />
      <TextField
        label="Brands to leave out"
        value={form.excluded}
        onChange={(event) => setForm((prev) => ({ ...prev, excluded: event.target.value }))}
        multiline
        minRows={2}
        helperText="Optional. One name per line. This does not list the brands to compare."
      />
      {error ? <Alert severity="error">{error}</Alert> : null}
      <Box>
        <Button
          variant="contained"
          disabled={save.isPending}
          onClick={() => {
            const built = comparabilityPayload(form);
            if (!built.ok) {
              setError(built.error);
              return;
            }
            setError(null);
            save.mutate(built.value);
          }}
        >
          Save comparability
        </Button>
      </Box>
    </Stack>
  );
}
