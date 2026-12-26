'use client';

import { Paper, Typography } from '@mui/material';
import { Suspense } from 'react';

import { PageHeader } from '@/components/PageHeader';
import { SkuAssumptionGaps } from '@/features/commercial-planner/SkuAssumptionGaps';
import { SkuEconomicsImport } from '@/features/commercial-planner/SkuEconomicsImport';
import { navPageChrome } from '@/features/shell/navPageChrome';

export default function CostsPage() {
  return (
    <>
      <PageHeader {...navPageChrome('/costs')} />
      <Paper sx={{ p: 2 }}>
        <Suspense fallback={<Typography color="text.secondary">Loading…</Typography>}>
          <SkuAssumptionGaps />
        </Suspense>
        <SkuEconomicsImport />
      </Paper>
    </>
  );
}
