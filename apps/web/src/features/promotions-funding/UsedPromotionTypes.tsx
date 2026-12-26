'use client';

import { Alert, Button, Stack, Typography } from '@mui/material';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { useCurrentUser } from '@/features/shell/useCurrentUser';
import { userFacingError } from '@/features/workbench-ui/TenantConfigNotice';
import { apiGet, apiPut } from '@/lib/api';

type UsedTypes = { saved: string[]; suggested: { promotion_type: string; cases: number }[] };

const USED_TYPES_KEY = ['cpor', 'promotion-types', 'used'] as const;

/**
 * Promotion types already on this tenant's own cases but not in its saved list. One press saves one name.
 * The list stays editable in Settings. Only an admin can save it.
 */
export function UsedPromotionTypes({
  onSaved,
  refreshProfile = true,
}: {
  onSaved?: (name: string) => void;
  /** Settings keeps its own unsaved form, so it must not reload the profile under the person typing. */
  refreshProfile?: boolean;
}) {
  const qc = useQueryClient();
  const { data: me } = useCurrentUser();
  const isAdmin = String(me?.role ?? '').toLowerCase() === 'admin';
  const { data } = useQuery({
    queryKey: USED_TYPES_KEY,
    queryFn: ({ signal }) => apiGet<UsedTypes>('/api/v1/cpor/meta/promotion-types/used', { signal }),
  });
  const save = useMutation({
    mutationFn: async (name: string) => {
      // Read the saved list again first, so a change made elsewhere is not overwritten.
      const now = await apiGet<UsedTypes>('/api/v1/cpor/meta/promotion-types/used');
      if (now.saved.includes(name)) return;
      await apiPut('/api/v1/auth/tenant-commercial-profile', { cpor_promotion_types: [...now.saved, name] });
    },
    onSuccess: async (_result, name) => {
      onSaved?.(name);
      await qc.invalidateQueries({ queryKey: ['cpor', 'promotion-types'] });
      await qc.invalidateQueries({
        queryKey: ['auth', 'tenant-commercial-profile'],
        refetchType: refreshProfile ? 'active' : 'none',
      });
    },
  });
  const suggested = data?.suggested ?? [];
  if (suggested.length === 0) return null;
  return (
    <Alert severity="info" icon={false} data-testid="used-promotion-types" sx={{ mb: 1 }}>
      <Typography variant="body2" sx={{ mb: 0.75 }}>
        {isAdmin
          ? 'These promotion types are on your own cases but not saved yet. Press one to save it. You can edit the list in Settings.'
          : 'These promotion types are on your own cases but not saved yet. An admin can save them here or in Settings.'}
      </Typography>
      <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap>
        {suggested.map((row) => (
          <Button
            key={row.promotion_type}
            size="small"
            variant="outlined"
            disabled={!isAdmin || save.isPending}
            onClick={() => save.mutate(row.promotion_type)}
          >
            Save {row.promotion_type} ({row.cases} case{row.cases === 1 ? '' : 's'})
          </Button>
        ))}
      </Stack>
      {save.isError ? (
        <Typography variant="body2" color="error" sx={{ mt: 0.75 }} role="alert">
          {userFacingError(save.error)}
        </Typography>
      ) : null}
    </Alert>
  );
}
