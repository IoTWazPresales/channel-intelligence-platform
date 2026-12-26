import type { CapabilityItem } from '@/features/workbench-ui/CapabilityLedger';

/** Honest production capability table — same jobs as the lab, no N-0010 jargon (I5). */
export const PLANNER_CAPABILITIES: CapabilityItem[] = [
  {
    label: 'Propose a plan from the sell-through run rate, past promotions, reported stock, cover target and sell-through MAC',
    state: 'partial',
    note: 'Build a plan from the customer and period using the sell-through run rate, past promotions, shelf prices, reported stock, the cover target and sell-through MAC. Use suggested quantities fills empty lines and keeps what you typed. Flags do not block. A seed case is optional. Slow or unsold stock can raise a draft promotion, or a move or return that is not a support claim.',
  },
  {
    label: 'Create and edit plans manually (lines, layers, parameters)',
    state: 'live',
    note: 'You can add and edit the case and its lines, and move it through the stages. Header and line edits are draft or rejected only.',
  },
  {
    label: 'Waterfall and validation (dealer price, support/unit, budget check, flags)',
    state: 'live',
    note: 'Figures are recalculated for you. Flags never block. List support is the sum of line totals, same as the workspace.',
  },
  {
    label: 'Evidence behind each line in one view',
    state: 'live',
    note: 'Each line shows a suggested price and quantity with a range and its evidence, and the suggested cost. Deliveries before the start are not counted yet. High cover does not write cover policy and does not block a save. Uplift from claim evidence is not derived.',
  },
  {
    label: 'Export in the customer’s promotion-plan format',
    state: 'partial',
    note: 'Export writes the plan in the stored mapping profile’s headers. The older fixed workbook route is unchanged.',
  },
  {
    label: 'Uplift, elasticity, effectiveness',
    state: 'planned',
    note: 'Not derived until ≥5 settled cases with claim evidence — never estimated.',
  },
];

export const TEMPLATE_CAPABILITIES: CapabilityItem[] = [
  {
    label: 'Upload historical cases',
    state: 'live',
    note: 'Upload historical cases opens the Import Centre: upload the workbook, check the column mapping, validate, resolve names, and apply. Products, customers, and distributors are not created from the file.',
  },
  {
    label: 'Store a profile: sheet roles, column map, value maps',
    state: 'live',
    note: 'A stored column map for past promotion workbooks. Historical imports use it today.',
  },
  {
    label: 'Confirm a mapping in the shared mapping panel',
    state: 'live',
    note: 'This screen uses the shared column-mapping panel. A change here is applied on the next historical import.',
  },
  {
    label: 'Learn a profile from an example workbook',
    state: 'partial',
    note: 'Open Learn from a workbook to detect the headers. Suggesting a map from a file is not a separate step.',
  },
  {
    label: 'Render an export in the profile’s layout',
    state: 'live',
    note: 'Export writes a plan back into the stored column layout. The older fixed workbook route is unchanged.',
  },
];
