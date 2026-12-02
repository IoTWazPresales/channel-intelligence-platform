'use client';

import { Box, Button, Typography } from '@mui/material';

import { notConfiguredCodes, TenantConfigNotice } from '@/features/workbench-ui/TenantConfigNotice';

/** Contained page error. Replaces the Next.js full-window "Application error" screen. */
export default function RouteError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  const codes = notConfiguredCodes(error);
  if (codes.length) return <TenantConfigNotice codes={codes} />;
  return (
    <Box sx={{ p: 3 }} data-testid="route-error" role="alert">
      <Typography variant="h6" component="h2" gutterBottom>
        This page hit an unexpected error.
      </Typography>
      <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
        The rest of the app is still available. Try the page again.
      </Typography>
      <Button variant="contained" onClick={reset}>
        Try again
      </Button>
    </Box>
  );
}
