'use client';

import { Link } from '@mui/material';
import NextLink from 'next/link';

import { costsHref } from '@/features/commercial-planner/quarterValues';

/** Where to add the quarter's missing values. Nothing when none is missing. */
export function SkuGapsLink({ items, period }: { items: number; period: string }) {
  if (!items || !period) return null;
  return (
    <Link component={NextLink} href={costsHref(period)} variant="caption" data-testid="sku-gaps-link">
      Add costs and reserves for {period}
    </Link>
  );
}
