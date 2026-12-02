'use client';

import { useQuery, type QueryClient } from '@tanstack/react-query';
import { Fragment, useEffect, type ReactNode } from 'react';

import { setMoneyFormat, useMoneyFormat } from '@/features/settings/moneyFormat';
import { useCurrentUser } from '@/features/shell/useCurrentUser';
import { apiGet } from '@/lib/api';

export const TENANT_PROFILE_QUERY_ROOT = ['auth', 'tenant-commercial-profile'] as const;

/** Drops the in-memory format and every cached tenant profile. Logout must call this. */
export function releaseTenantMoney(client: QueryClient): void {
  setMoneyFormat({ locale: null, primaryCurrency: null });
  client.removeQueries({ queryKey: TENANT_PROFILE_QUERY_ROOT });
}

type ProfileMoney = {
  currency_code?: string | null;
  formatting_locale?: string | null;
};

/** Keeps money formatting on the tenant profile the shell already loads. */
export function MoneyFormatBridge() {
  const me = useCurrentUser();
  const tenantId = me.data?.tenant_id ?? null;
  const query = useQuery({
    queryKey: [...TENANT_PROFILE_QUERY_ROOT, tenantId],
    enabled: Boolean(tenantId),
    queryFn: () => apiGet<ProfileMoney>('/api/v1/auth/tenant-commercial-profile'),
    staleTime: 30_000,
  });

  useEffect(() => {
    if (!tenantId || !query.data) return;
    setMoneyFormat({
      locale: query.data.formatting_locale ?? null,
      primaryCurrency: query.data.currency_code ?? null,
    });
  }, [query.data, tenantId]);

  return null;
}

/**
 * The app-router slot under the shell is a layout router. It ignores unknown
 * props and renders a cached page element, so stamping that slot does not
 * re-render the page. The key remounts the slot when the tenant locale or
 * primary currency arrives, which runs the page again. The key is stable
 * after that, so later edits in the page are kept.
 */
export function MoneyFormatScope({ children }: { children: ReactNode }) {
  const format = useMoneyFormat();
  const token = `${format.locale ?? ''}|${format.primaryCurrency ?? ''}`;
  return <Fragment key={token}>{children}</Fragment>;
}
