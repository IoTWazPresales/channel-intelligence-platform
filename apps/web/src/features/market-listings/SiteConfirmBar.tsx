'use client';

import { Link as MuiLink, Typography } from '@mui/material';
import NextLink from 'next/link';

import { useSiteCandidates } from './discoveryApi';

/** One line on Monitored listings. The review actions live on Discover & link. */
export function SiteConfirmBar() {
  const queue = useSiteCandidates();
  const count = queue.data?.items.length ?? 0;
  if (!queue.isPending && !queue.isError && count === 0) return null;
  const label = queue.isPending
    ? 'Loading sites waiting for review…'
    : queue.isError
      ? 'Sites waiting for review could not be loaded'
      : `${count} sites waiting for review → Review`;
  return (
    <Typography variant="body2" data-testid="site-confirm-bar">
      <MuiLink
        component={NextLink}
        href="/listing-capture?tab=discovery#discover-section-queue"
        underline="hover"
      >
        {label}
      </MuiLink>
    </Typography>
  );
}
