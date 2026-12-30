/**
 * Every matching screen has to offer the actions its importer should have (BACKLOG-307).
 *
 * The list below is the agreement. An action that goes missing from a screen fails here, and so does
 * one that is added without being written down. A reason is given where an importer has none.
 * The list has the actions for ticked names; the drawer has them for the one name that is open.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactElement } from 'react';

import { StewardBulkActionInlineForm } from '@/features/import-steward/StewardBulkActionInlineForm';
import { useStewardBulkSteward } from '@/features/import-steward/useStewardBulkSteward';
import type { StewardBulkEngineConfig } from '@/features/import-steward/stewardEngine.types';

import { ShipmentBulkActionInlineForm } from '../shipment-evidence/ShipmentBulkActionInlineForm';
import type { ShipmentMappingCandidateRow } from '../shipment-evidence/shipmentMappingCandidateDisplay';
import { ShipmentCandidateDrawerActions, ShipmentStewardActionsProvider } from '../shipment-evidence/shipmentStewardRowActions';
import { CstBulkActionInlineForm } from './CstBulkActionInlineForm';
import { CstCandidateStewardDrawer } from './CstCandidateStewardDrawer';
import type { CstMappingCandidate } from './cstImportSteward.config';
import { DsiMappingStewardPanel, type DsiCandidateRow } from './dsi/dsi-mapping-steward-panel';
import { CporBulkActions, cporActionsFor } from './cpor/CporBulkActions';
import { CporCandidateStewardDrawer } from './cpor/CporCandidateStewardDrawer';
import { CporDrawerActions } from './cpor/CporHistoricalImportJobResolutionSection';
import { CPOR_BULK_CONFIG } from './cpor/cporHistoricalSteward.engineConfig';
import { CPOR_CASES_IMPORTER, CPOR_PAYMENTS_IMPORTER, CporImporterProvider, type CporImporter } from './cpor/cporImporter';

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
  // Payment files name no products. They name a case instead.
  cporPayments: ['map customer', 'map distributor', 'map case', 'create customer', 'create distributor', 'new case', 'ignore'],
};

/** Where the drawer has other actions than the list, with the reason. */
const DRAWER_SHOULD_HAVE = {
  ...SHOULD_HAVE,
  // DSI has a customer record of its own for sales without a named customer.
  dsi: [...SHOULD_HAVE.dsi, 'mark open channel'],
  // The drawer can make a distributor and set a special category. The list cannot.
  shipment: [...SHOULD_HAVE.shipment, 'create distributor', 'special category'],
};

const MEANS: Record<string, string> = {
  map_customer: 'map customer', map_distributor: 'map distributor', resolve_product: 'map product',
  map_case: 'map case', create_case: 'new case',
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

  it.each([
    ['historical CPOR cases', CPOR_CASES_IMPORTER, SHOULD_HAVE.cpor],
    ['CPOR payments', CPOR_PAYMENTS_IMPORTER, SHOULD_HAVE.cporPayments],
  ])('%s', async (_name, importer, expected) => {
    const found = new Set<string>();
    for (const { id: entity } of importer.tabs) {
      show(
        <CporImporterProvider value={importer}>
          <CporBulkActions importJobId={1} entity={entity} rows={[{ id: 1, token: 'Name', row_count: 1 }]}
            actions={cporActionsFor(entity, true)} initialAction="ignore" mayCreate onRun={() => {}} onClose={() => {}} />
        </CporImporterProvider>
      );
      (await menuActions()).forEach((a) => found.add(a));
      cleanup();
    }
    expect([...found].sort()).toEqual([...expected].sort());
  });

  it('CPOR has every action the distributor importer has', () => {
    expect(SHOULD_HAVE.dsi.filter((a) => !SHOULD_HAVE.cpor.includes(a))).toEqual([]);
    expect(SHOULD_HAVE.dsi.filter((a) => a !== 'map product' && !SHOULD_HAVE.cporPayments.includes(a))).toEqual([]);
  });
});

/** Every drawer button that acts on the open name, by what it does. */
const DRAWER_MEANS: Array<[RegExp, string]> = [
  [/^(close|cancel|refresh)|hide|show/i, ''],
  [/open channel/i, 'mark open channel'],
  [/special/i, 'special category'],
  [/^(ignore|reject)/i, 'ignore'],
  [/new case/i, 'new case'],
  [/^(create )?prov.*distributor/i, 'create distributor'],
  [/^(create )?prov/i, 'create ENTITY'],
  [/^(map|resolve|choose|use)/i, 'map ENTITY'],
];
function drawerActions(entity: string, onlyEnabled = false): string[] {
  return screen.getAllByRole('button').filter((b) => !onlyEnabled || !(b as HTMLButtonElement).disabled).map((b) => (b.textContent ?? '').trim()).filter(Boolean).map((text) => {
    const means = DRAWER_MEANS.find(([re]) => re.test(text));
    return means ? means[1].replace('ENTITY', entity) : `not in the list: ${text}`;
  }).filter(Boolean);
}

describe('each drawer offers the actions its importer should have', () => {
  const collect = (entities: string[], ui: (entity: string) => ReactElement, onlyEnabled = false) => {
    const found = new Set<string>();
    for (const entity of entities) {
      show(ui(entity));
      drawerActions(entity, onlyEnabled).forEach((a) => found.add(a));
      cleanup();
    }
    return [...found].sort();
  };

  it('distributor sales and inventory', () => {
    const types: Record<string, string> = {
      customer: 'customer_dealer_token', distributor: 'distributor_token', product: 'product_identifier',
    };
    const candidate = (entity: string) => ({
      id: 1, import_job_id: 1, entity_type: types[entity],
      normalized_key: 'name', row_count: 1, status: 'unresolved', context: {}, sample_raw_values: ['Name'], confidence_score: null,
    }) as unknown as DsiCandidateRow;
    expect(collect(['customer', 'distributor', 'product'], (entity) => (
      <DsiMappingStewardPanel importJobId={1} candidate={candidate(entity)} onDone={() => {}} />
    // This drawer shows the buttons of every type and turns off the ones that do not fit.
    ), true)).toEqual([...DRAWER_SHOULD_HAVE.dsi].sort());
  });

  it('shipments', () => {
    const row = (entity: string) => ({
      id: 1, entity_type: `shipment_${entity}`, status: 'unresolved', context: {}, normalized_key: 'name',
    }) as unknown as ShipmentMappingCandidateRow;
    expect(collect(['customer', 'distributor'], (entity) => (
      <ShipmentStewardActionsProvider importJobId={1} onInvalidate={() => {}}>
        <ShipmentCandidateDrawerActions row={row(entity)} />
      </ShipmentStewardActionsProvider>
    ))).toEqual([...DRAWER_SHOULD_HAVE.shipment].sort());
  });

  it('customer sell-through', () => {
    const candidate = {
      id: 1, import_job_id: 1, entity_type: 'cst_product_token', normalized_key: 'name', row_count: 1, total_units: 1,
      sample_raw_values: ['Name'], status: 'needs_review', suggestions: [], context: null,
    } as unknown as CstMappingCandidate;
    expect(collect(['product'], () => (
      <CstCandidateStewardDrawer candidate={candidate} entity="product" customerId={1} onClose={() => {}}
        onResolve={async () => {}} onIgnore={async () => {}} />
    ))).toEqual([...DRAWER_SHOULD_HAVE.cst].sort());
  });

  const cporDrawer = (importer: CporImporter) => collect(importer.tabs.map((t) => t.id), (id) => {
    const entity = importer.tabs.find((t) => t.id === id)!.id;
    const row = {
      id: 1, token: 'Name', entity_type: entity, normalized_key: 'Name', row_count: 1, status: 'unresolved', context: null,
      total_units: null, total_reported_value: null, sample_raw_values: null, match_reason: null, confidence_score: null, suggestions: [],
    };
    return (
      <CporImporterProvider value={importer}>
        <CporCandidateStewardDrawer candidate={row} entity={entity} onClose={() => {}} onMap={async () => {}} otherActions={(
          <CporDrawerActions importJobId={1} entity={entity} row={row} initialAction={null} mayCreate busy={false} onRun={() => {}} />
        )} />
      </CporImporterProvider>
    );
  });

  it('historical CPOR cases', () => expect(cporDrawer(CPOR_CASES_IMPORTER)).toEqual([...DRAWER_SHOULD_HAVE.cpor].sort()));
  it('CPOR payments', () => expect(cporDrawer(CPOR_PAYMENTS_IMPORTER)).toEqual([...DRAWER_SHOULD_HAVE.cporPayments].sort()));
});
