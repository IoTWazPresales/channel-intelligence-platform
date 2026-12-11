import { beforeEach, describe, expect, it, vi } from 'vitest';

import CporPlanTemplatesPage from './page';

const redirectMock = vi.hoisted(() => vi.fn());

vi.mock('next/navigation', () => ({ redirect: redirectMock }));
vi.mock('@/features/promotions-funding/FundingChrome', () => ({ FundingChrome: () => null }));
vi.mock('@/features/promotions-funding/PlanTemplatesSurface', () => ({ PlanTemplatesSurface: () => null }));

describe('Plan templates route', () => {
  beforeEach(() => redirectMock.mockReset());

  it.each([{ upload: '1' }, { learn: '1' }])('redirects the former upload wizard %o to the Import Centre', async (sp) => {
    await CporPlanTemplatesPage({ searchParams: Promise.resolve(sp) });
    expect(redirectMock).toHaveBeenCalledWith('/admin/imports?template=cpor_historical_cases');
  });

  it('still shows Plan templates without upload parameters', async () => {
    const out = await CporPlanTemplatesPage({ searchParams: Promise.resolve({}) });
    expect(redirectMock).not.toHaveBeenCalled();
    expect(out).toBeTruthy();
  });
});
