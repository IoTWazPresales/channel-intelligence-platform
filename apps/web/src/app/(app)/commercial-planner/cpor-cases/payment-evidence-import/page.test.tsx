import { beforeEach, describe, expect, it, vi } from 'vitest';

import CporPaymentEvidenceImportRedirect from './page';

const redirectMock = vi.hoisted(() => vi.fn());

vi.mock('next/navigation', () => ({ redirect: redirectMock }));

describe('former payment-evidence import page', () => {
  beforeEach(() => redirectMock.mockReset());

  it('redirects to the Import Centre with CPOR payment evidence selected', async () => {
    await CporPaymentEvidenceImportRedirect({ searchParams: Promise.resolve({}) });
    expect(redirectMock).toHaveBeenCalledWith('/admin/imports?template=cpor_payment_evidence');
  });

  it('keeps the case ID focus', async () => {
    await CporPaymentEvidenceImportRedirect({ searchParams: Promise.resolve({ code: 'C25659655' }) });
    expect(redirectMock).toHaveBeenCalledWith('/admin/imports?template=cpor_payment_evidence&code=C25659655');
  });
});
