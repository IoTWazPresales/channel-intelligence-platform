import { describe, expect, it } from 'vitest';

import { CPOR_IMPORT_STEPS, cporStepForJob, isCporImportSlug } from './CporImportFlow';

describe('CporImportFlow helpers', () => {
  it('recognises only the two CPOR Import Centre types', () => {
    expect(isCporImportSlug('cpor_historical_cases')).toBe(true);
    expect(isCporImportSlug('cpor_payment_evidence')).toBe(true);
    expect(isCporImportSlug('distributor_inventory')).toBe(false);
    expect(isCporImportSlug(null)).toBe(false);
  });

  it('runs the shared flow: type, details, upload, mapping, validate & resolve, apply', () => {
    expect(CPOR_IMPORT_STEPS).toEqual([
      'Import type',
      'Template details',
      'Upload file',
      'Column mapping',
      'Validate & resolve',
      'Apply',
    ]);
  });

  it('reopens a job (?job=) at the step its stage implies', () => {
    expect(cporStepForJob('uploaded', 'pending')).toBe(3);
    expect(cporStepForJob('failed', 'failed')).toBe(3);
    expect(cporStepForJob('uploaded', 'running')).toBe(4);
    expect(cporStepForJob('validated', 'completed')).toBe(4);
    expect(cporStepForJob('loaded', 'completed')).toBe(5);
  });
});
