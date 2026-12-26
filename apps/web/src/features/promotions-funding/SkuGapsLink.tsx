'use client';

import { Link } from '@mui/material';
import NextLink from 'next/link';

import { skuGapsHref } from './reservation';

/** Where to add the missing SKU assumptions. Nothing when none is missing. */
export function SkuGapsLink({ items, period }: { items: number; period: string }) {
  if (!items || !period) return null;
  return (
    <Link component={NextLink} href={skuGapsHref(period)} variant="caption" data-testid="sku-gaps-link">
      Add SKU assumptions for {period}
    </Link>
  );
}
