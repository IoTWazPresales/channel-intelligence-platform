'use client';

import { TargetBuilder } from '@/features/dashboards/TargetBuilder';
import { DomainHeader } from '@/features/workbench-ui/DomainHeader';
import { ObservedTenantConfigNotice } from '@/features/workbench-ui/TenantConfigNotice';
import { WorkbenchCanvas } from '@/features/workbench-ui/WorkbenchCanvas';

export default function TargetsPage() {
  return (
    <WorkbenchCanvas>
      <DomainHeader
        crumbs={[{ label: 'Chart builder', href: '/dashboards' }, { label: 'Targets' }]}
        title="What does good look like?"
        description="Choose a measure, set a target, and keep progress in view."
      />
      <ObservedTenantConfigNotice />
      <TargetBuilder />
    </WorkbenchCanvas>
  );
}
