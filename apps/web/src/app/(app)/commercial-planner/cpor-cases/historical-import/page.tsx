import { redirect } from 'next/navigation';
import { Suspense } from 'react';

import { CPOR_HISTORICAL_IMPORT_HREF } from '@/features/promotions-funding/cporImportLinks';
import { FundingChrome } from '@/features/promotions-funding/FundingChrome';
import { PlanTemplatesSurface } from '@/features/promotions-funding/PlanTemplatesSurface';

/**
 * Plan templates. The former upload wizard (`?upload=1`, `?learn=1`) is now the Import Centre's
 * CPOR historical cases import (Warren 11 Dec 2026); those links redirect there.
 */
export default async function CporPlanTemplatesPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const sp = await searchParams;
  if (sp.upload === '1' || sp.learn === '1') redirect(CPOR_HISTORICAL_IMPORT_HREF);
  return (
    <Suspense fallback={null}>
      <FundingChrome>
        <PlanTemplatesSurface />
      </FundingChrome>
    </Suspense>
  );
}
