'use client';

import { PlanningChrome } from '@/features/planning/PlanningChrome';
import { PlanningOverview } from '@/features/planning/PlanningOverview';

export default function PlanningPage() {
  return (
    <PlanningChrome>
      <PlanningOverview />
    </PlanningChrome>
  );
}
