'use client';

import { Box, Paper, Typography } from '@mui/material';
import { useSearchParams } from 'next/navigation';
import { Suspense } from 'react';

import { PageHeader } from '@/components/PageHeader';
import { QuarterValuesPanel } from '@/features/commercial-planner/QuarterValuesPanel';
import { navPageChrome } from '@/features/shell/navPageChrome';

function FromLink() {
  const params = useSearchParams();
  const customer = Number(params.get('customer'));
  return <QuarterValuesPanel quarter={params.get('quarter')} customerId={customer > 0 ? customer : null} />;
}

export default function CostsPage() {
  return (
    <Box sx={{ px: { xs: 2, sm: 3 }, py: 2 }}>
      <PageHeader {...navPageChrome('/costs')} />
      <Paper sx={{ p: 2 }}>
        <Suspense fallback={<Typography color="text.secondary">Loading…</Typography>}>
          <FromLink />
        </Suspense>
      </Paper>
    </Box>
  );
}
