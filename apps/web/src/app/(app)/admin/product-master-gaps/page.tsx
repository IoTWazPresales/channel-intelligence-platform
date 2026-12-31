'use client';

import { StewardWriteGate } from '@/components/StewardWriteGate';
import { DataChrome } from '@/features/data-stewardship/DataChrome';
import { ProductMasterGapTabs } from '@/features/imports/ProductMasterGapTabs';

export default function ProductMasterGapsPage() {
  return (
    <DataChrome>
      <StewardWriteGate>
        <ProductMasterGapTabs />
      </StewardWriteGate>
    </DataChrome>
  );
}
