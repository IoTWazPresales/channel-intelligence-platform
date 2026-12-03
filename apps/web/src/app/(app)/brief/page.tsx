import { OverviewHub } from '@/features/overview/OverviewHub';
import { WorkbenchCanvas } from '@/features/workbench-ui/WorkbenchCanvas';

/** The home page: OverviewHub draws its own header (h1 "Dashboard" and one line of period, accounts and data date). */
export default function BriefPage() {
  return (
    <WorkbenchCanvas>
      <OverviewHub />
    </WorkbenchCanvas>
  );
}
