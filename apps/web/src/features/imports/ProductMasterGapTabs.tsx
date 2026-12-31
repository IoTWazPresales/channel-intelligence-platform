'use client';

import { Box, Tab, Tabs } from '@mui/material';
import { useState } from 'react';

import { ProductMasterGapWorklistView } from './ProductMasterGapWorklistView';
import { StoredRowFillView } from './StoredRowFillView';

/** Codes without a product, and stored rows that would get one now. */
export function ProductMasterGapTabs() {
  const [tab, setTab] = useState<'gaps' | 'stored'>('gaps');
  return (
    <Box>
      <Tabs value={tab} onChange={(_e, v: typeof tab) => setTab(v)} aria-label="Product catalogue gaps">
        <Tab value="gaps" label="Open codes" id="pmg-tab-gaps" aria-controls="pmg-panel" />
        <Tab value="stored" label="Stored rows to fill" id="pmg-tab-stored" aria-controls="pmg-panel" />
      </Tabs>
      <Box role="tabpanel" id="pmg-panel" aria-labelledby={`pmg-tab-${tab}`} sx={{ pt: 2 }}>
        {tab === 'gaps' ? <ProductMasterGapWorklistView /> : <StoredRowFillView />}
      </Box>
    </Box>
  );
}
