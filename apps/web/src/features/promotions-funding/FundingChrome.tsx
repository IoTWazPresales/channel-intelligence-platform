'use client';

import { Button } from '@mui/material';
import { useQuery } from '@tanstack/react-query';
import NextLink from 'next/link';
import { usePathname, useRouter } from 'next/navigation';

import { fmtCompact, fmtPct } from '@/features/promotions-funding/format';
import { countPlanning } from '@/features/promotions-funding/lifecycle';
import { cporFundingChromeQueryOptions, cporSettlementBookQueryOptions } from '@/features/promotions-funding/cporQueryOptions';
import { BASE_COUNTS_URL, type CaseCounts } from '@/features/promotions-funding/plannerCards';
import { useBriefSignals } from '@/features/shell/useBriefSignals';
import { apiGet } from '@/lib/api';
import { DomainHeader } from '@/features/workbench-ui/DomainHeader';
import { WorkbenchCanvas } from '@/features/workbench-ui/WorkbenchCanvas';
import { LensTabs } from '@/features/workbench-ui/controls';
import type { ReactNode } from 'react';

import { cporPaymentImportHref } from './cporImportLinks';

export const FUNDING_TITLE = 'Promotions & Funding';

export const FUNDING_DESCRIPTION =
  'One promotion case from plan to settlement: propose or author the plan, approve it, watch it run, claim and settle the support.';

export type FundingLens = 'planner' | 'book' | 'claims' | 'payments' | 'templates' | 'pricing' | 'budgets';

const LENSES: { value: FundingLens; label: string; href: string }[] = [
  { value: 'planner', label: 'Promotion planner', href: '/promotions' },
  { value: 'book', label: 'Case book', href: '/commercial-planner/cpor-cases' },
  { value: 'claims', label: 'Claims evidence', href: '/commercial-planner/cpor-cases/claims' },
  // CPOR payment evidence is uploaded in the Import Centre (Warren 11 Dec 2026).
  { value: 'payments', label: 'Payments', href: cporPaymentImportHref() },
  { value: 'templates', label: 'Plan templates', href: '/commercial-planner/cpor-cases/historical-import' },
  { value: 'pricing', label: 'Terms & assumptions', href: '/admin/customer-commercial-terms' },
  { value: 'budgets', label: 'Budget ledger', href: '/budgets' },
];

export function fundingLensFromPath(pathname: string): FundingLens {
  if (pathname.startsWith('/promotions')) return 'planner';
  if (pathname.includes('/cpor-cases/claims')) return 'claims';
  if (pathname.includes('/payment-evidence-import')) return 'payments';
  if (pathname.includes('/historical-import')) return 'templates';
  if (pathname.includes('/customer-commercial-terms')) return 'pricing';
  if (pathname.startsWith('/budgets') || pathname.startsWith('/budget-requests')) return 'budgets';
  return 'book';
}

type SettlementBook = {
  book_total?: number;
  currency_code?: string | null;
  currency_not_configured?: boolean;
  open_case_count?: number;
};

type PortfolioIntel = {
  totals?: { delivery_rate?: number | null };
  evidence_basis_mix?: { claim_evidenced?: number; source_attested?: number; none?: number };
};

export function FundingChrome({
  counts,
  title,
  hideDomainHeader = false,
  children,
}: {
  counts?: Partial<Record<FundingLens, number>>;
  title?: string;
  /**
   * For entity-detail routes that already render their own DomainHeader (the settlement
   * desk names the case and carries the stage CTA). Keeps the canvas inset and the lens
   * tabs so the route sits inside the domain, without stacking two page headers.
   */
  hideDomainHeader?: boolean;
  children?: ReactNode;
}) {
  const pathname = usePathname() || '/';
  const router = useRouter();
  const lens = fundingLensFromPath(pathname);

  const { data: listPage } = useQuery(cporFundingChromeQueryOptions());
  const { data: settlement } = useQuery(cporSettlementBookQueryOptions());
  // Only feeds the header meta line, so it is not read when the header is hidden.
  const { data: portfolio } = useQuery({
    queryKey: ['cpor', 'intelligence', 'portfolio'],
    queryFn: ({ signal }) => apiGet<PortfolioIntel>('/api/v1/cpor/intelligence/portfolio', { signal }),
    staleTime: 60_000,
    enabled: !hideDomainHeader,
  });
  // The shared reader (same key as the app shell), so the page issues one brief/signals request.
  const { data: briefMeta } = useBriefSignals();

  // N9 (live audit 2026-11-19): until the counts arrive show a loading marker, never 0.
  const countsLoaded = listPage?.status_counts != null;
  const statusCounts = listPage?.status_counts ?? {};
  const planningN = countsLoaded ? countPlanning(statusCounts) : null;
  const liveN = countsLoaded ? (statusCounts.active ?? 0) : null;
  const endedN = countsLoaded ? (statusCounts.ended ?? 0) : null;
  const period = briefMeta?.tenant_period || briefMeta?.tenant_stamp || '';
  const bookAmt = settlement?.book_total;
  const delivery = portfolio?.totals?.delivery_rate ?? null;
  const meta = [
    period || null,
    countsLoaded ? `${planningN} plans in planning (draft / proposed / approved)` : 'Loading counts…',
    countsLoaded ? `${liveN} live` : null,
    countsLoaded ? `${endedN} ended` : null,
    bookAmt != null ? `book ${fmtCompact(bookAmt, settlement?.currency_code)}` : null,
    delivery != null ? `delivery rate ${fmtPct(delivery)} (mixed evidence)` : null,
  ]
    .filter(Boolean)
    .join(' · ');

  // Step 2 (N-0122): the Promotion planner tab counts what the planner shows, open customer sell-through cases in
  // planning (same request and cache key as the planner's cards), never the whole book with sell-out. Warren: "The
  // promotion planner shows customer promotions, never sell-out." The meta line and the Case book tab keep the book.
  const { data: plannerCounts } = useQuery({
    queryKey: ['cpor', 'cases', 'counts', 'base'],
    queryFn: ({ signal }) => apiGet<CaseCounts>(BASE_COUNTS_URL, { signal }),
    staleTime: 30_000,
  });
  const plannerTabN =
    plannerCounts?.status_counts_current != null ? countPlanning(plannerCounts.status_counts_current) : undefined;

  const tabCounts: Partial<Record<FundingLens, number>> = {
    planner: plannerTabN,
    book: settlement?.open_case_count ?? listPage?.total,
    ...counts,
  };

  return (
    <WorkbenchCanvas>
      {hideDomainHeader ? null : (
      <DomainHeader
        crumbs={
          title
            ? [{ label: FUNDING_TITLE, href: '/promotions' }, { label: title }]
            : [{ label: FUNDING_TITLE }]
        }
        title={FUNDING_TITLE}
        description={FUNDING_DESCRIPTION}
        meta={meta}
        actions={
          <>
            <Button variant="outlined" size="small" component={NextLink} href="/reports">
              Open in Reports
            </Button>
            <Button variant="outlined" size="small" component={NextLink} href="/admin/imports">
              Import claims / payments
            </Button>
            <Button
              variant="contained"
              size="small"
              component={NextLink}
              href="/promotions?new=1"
              data-testid="funding-new-plan"
            >
              New promotion plan
            </Button>
          </>
        }
      />
      )}
      <LensTabs
        value={lens}
        onChange={(next) => {
          const href = LENSES.find((l) => l.value === next)?.href;
          if (href) router.push(href);
        }}
        ariaLabel="Promotions & Funding lenses"
        lenses={LENSES.map((l) => ({ value: l.value, label: l.label, count: tabCounts[l.value] }))}
      />
      {children}
    </WorkbenchCanvas>
  );
}

export function FundingNewPlanButton({ onClick }: { onClick: () => void }) {
  return (
    <Button variant="contained" size="small" onClick={onClick} data-testid="funding-new-plan">
      New promotion plan
    </Button>
  );
}
