/**
 * Every matching screen has to offer the actions its importer should have (BACKLOG-307).
 *
 * The list below is the agreement. An action that goes missing from a screen fails here, and so does
 * one that is added without being written down. A reason is given where an importer has none.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactElement } from 'react';

import { StewardBulkActionInlineForm } from '@/features/import-steward/StewardBulkActionInlineForm';
import { useStewardBulkSteward } from '@/features/import-steward/useStewardBulkSteward';
import type { StewardBulkEngineConfig } from '@/features/import-steward/stewardEngine.types';

import { ShipmentBulkActionInlineForm } from '../shipment-evidence/ShipmentBulkActionInlineForm';
import { CstBulkActionInlineForm } from './CstBulkActionInlineForm';
import { CporBulkActions, cporActionsFor } from './cpor/CporBulkActions';
import { CPOR_BULK_CONFIG } from './cpor/cporHistoricalSteward.engineConfig';

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  apiGet: vi.fn(async () => ({ items: [] })),
  apiPost: vi.fn(),
}));

const SHOULD_HAVE = {
  dsi: ['map customer', 'map distributor', 'map product', 'create customer', 'create distributor', 'ignore'],
  // Shipments have no product names to match: products come from item codes.
  shipment: ['map customer', 'map distributor', 'create customer', 'ignore'],
  // No new customers from sell-through files (Warren, 4 December 2026).
  cst: ['map product', 'ignore'],
  cpor: ['map customer', 'map distributor', 'map product', 'create customer', 'create distributor', 'ignore'],
};

const MEANS: Record<string, string> = {
  map_customer: 'map customer', map_distributor: 'map distributor', resolve_product: 'map product',
  create_provisional_customer: 'create customer', create_provisional_distributor: 'create distributor', ignore: 'ignore',
};

function Wired({ children }: { children: (bulk: ReturnType<typeof useStewardBulkSteward>) => ReactElement }) {
  return children(useStewardBulkSteward({
    importJobId: 1, selectedIds: [1], setSelectedIds: () => {}, setBulkMode: () => {}, onInvalidate: () => {},
    config: CPOR_BULK_CONFIG as StewardBulkEngineConfig,
  }));
}

const show = (ui: ReactElement) =>
  render(<QueryClientProvider client={new QueryClient()}>{ui}</QueryClientProvider>);

/** Values of a menu, or what the buttons of the form say. */
async function menuActions(): Promise<string[]> {
  fireEvent.mouseDown(screen.getByRole('combobox', { name: /^(Bulk action|Action)$/ }));
  const list = await screen.findByRole('listbox');
  return within(list).getAllByRole('option').map((o) => MEANS[o.getAttribute('data-value') ?? '']).filter(Boolean) as string[];
}

const BUTTON_MEANS: Array<[RegExp, string]> = [
  [/^map .*distributor/i, 'map distributor'],
  [/^map .*(channel partner|customer)/i, 'map customer'],
  [/provisional/i, 'create customer'],
  [/product|^map/i, 'map product'],
  [/^(ignore|reject)/i, 'ignore'],
];
const buttonActions = () => [...new Set(screen.getAllByRole('button')
  .map((b) => (b.textContent ?? '').trim())
  .filter((t) => !/^(cancel|preview|apply)/i.test(t))
  .map((t) => BUTTON_MEANS.find(([re]) => re.test(t))?.[1] ?? `not in the list: ${t}`))];

afterEach(cleanup);

describe('each matching screen offers the actions its importer should have', () => {
  it('distributor sales and inventory', async () => {
    show(<Wired>{(bulk) => (
      <StewardBulkActionInlineForm bulk={bulk} regions={[]} channels={[]} onCancel={() => {}} testIds={CPOR_BULK_CONFIG.bulkTestIds} />
    )}</Wired>);
    expect((await menuActions()).sort()).toEqual([...SHOULD_HAVE.dsi].sort());
  });

  it('shipments', () => {
    show(<Wired>{(bulk) => (
      <ShipmentBulkActionInlineForm bulk={bulk} selectedIds={[1]} bulkProvNamesById={{}} setBulkProvName={() => {}}
        onCancel={() => {}} testIds={CPOR_BULK_CONFIG.bulkTestIds} />
    )}</Wired>);
    expect(buttonActions().sort()).toEqual([...SHOULD_HAVE.shipment].sort());
  });

  it('customer sell-through', () => {
    show(<Wired>{(bulk) => (
      <CstBulkActionInlineForm bulk={bulk} entityTab="product" onCancel={() => {}} testIds={CPOR_BULK_CONFIG.bulkTestIds} />
    )}</Wired>);
    expect(buttonActions().sort()).toEqual([...SHOULD_HAVE.cst].sort());
  });

  it('historical CPOR cases', async () => {
    const found = new Set<string>();
    for (const entity of ['product', 'customer', 'distributor'] as const) {
      show(<CporBulkActions importJobId={1} entity={entity} rows={[{ id: 1, token: 'Name', row_count: 1 }]}
        actions={cporActionsFor(entity, true)} initialAction="ignore" mayCreate onRun={() => {}} onClose={() => {}} />);
      (await menuActions()).forEach((a) => found.add(a));
      cleanup();
    }
    expect([...found].sort()).toEqual([...SHOULD_HAVE.cpor].sort());
  });

  it('CPOR has every action the distributor importer has', () => {
    expect(SHOULD_HAVE.dsi.filter((a) => !SHOULD_HAVE.cpor.includes(a))).toEqual([]);
  });
});
