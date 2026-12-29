'use client';

import { createContext, useContext } from 'react';

import type { StewardBulkEngineConfig, StewardPlanEngineConfig } from '@/features/import-steward/stewardEngine.types';

import type { CporImporterId } from './cporHistoricalImportApi';
import {
  CPOR_ENTITY_TAB_DEFS,
  CPOR_HISTORICAL_STEWARD_CONFIG,
  CPOR_PAYMENT_STEWARD_CONFIG,
  CPOR_PAYMENT_TAB_DEFS,
  type CporEntityTabDef,
  type CporStewardConfig,
} from './cporHistoricalSteward.config';
import {
  CPOR_BULK_CONFIG,
  CPOR_HISTORICAL_ENGINE_CONFIG,
  CPOR_PAYMENT_BULK_CONFIG,
  CPOR_PAYMENT_ENGINE_CONFIG,
} from './cporHistoricalSteward.engineConfig';

/** What the shared matching screen needs to know about the import it works on. */
export type CporImporter = {
  id: CporImporterId;
  /** Payments: amounts per currency in place of units and support. */
  payments: boolean;
  tabs: ReadonlyArray<CporEntityTabDef>;
  steward: CporStewardConfig;
  engine: StewardPlanEngineConfig;
  bulk: StewardBulkEngineConfig;
  testIdPrefix: string;
};

export const CPOR_CASES_IMPORTER: CporImporter = {
  id: 'historical',
  payments: false,
  tabs: CPOR_ENTITY_TAB_DEFS,
  steward: CPOR_HISTORICAL_STEWARD_CONFIG,
  engine: CPOR_HISTORICAL_ENGINE_CONFIG,
  bulk: CPOR_BULK_CONFIG,
  testIdPrefix: 'cpor-historical',
};

export const CPOR_PAYMENTS_IMPORTER: CporImporter = {
  id: 'payments',
  payments: true,
  tabs: CPOR_PAYMENT_TAB_DEFS,
  steward: CPOR_PAYMENT_STEWARD_CONFIG,
  engine: CPOR_PAYMENT_ENGINE_CONFIG,
  bulk: CPOR_PAYMENT_BULK_CONFIG,
  testIdPrefix: 'cpor-payment',
};

const CporImporterContext = createContext<CporImporter>(CPOR_CASES_IMPORTER);

export const CporImporterProvider = CporImporterContext.Provider;

export const useCporImporter = () => useContext(CporImporterContext);
