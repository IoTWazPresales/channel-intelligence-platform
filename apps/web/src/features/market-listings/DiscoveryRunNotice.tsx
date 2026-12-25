'use client';

import { Button, Snackbar } from '@mui/material';
import Link from 'next/link';
import { useEffect, useRef, useState } from 'react';

import { discoveryRunActive, useDiscoveryCurrent, waitText } from '@/features/market-listings/discoveryApi';

const DISCOVER = '/listing-capture?tab=discovery';

function noticeFor(status: string): string | null {
  if (status === 'done') return 'Discovery finished. Review the preview before anything is saved.';
  if (status === 'failed') return 'Discovery failed. Open Discover sites to see it.';
  if (status === 'cancelled') return 'Discovery was cancelled.';
  return null;
}

/** The current discovery run, on every page. A finish is a notice; the live log dock still has the worker lines. */
export function DiscoveryRunNotice() {
  const current = useDiscoveryCurrent();
  const run = current.data?.run ?? null;
  const previous = useRef<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    const status = run?.status ?? null;
    const before = previous.current;
    previous.current = status;
    if (!before || !status || before === status) return;
    if (!discoveryRunActive(before)) return;
    const text = noticeFor(status);
    if (text) setNotice(text);
  }, [run?.status]);

  const active = discoveryRunActive(run?.status);
  const progress = run && run.progress.total > 0 ? ` ${run.progress.done}/${run.progress.total}` : '';

  return (
    <>
      {active ? (
        <Button
          component={Link}
          href={DISCOVER}
          size="small"
          variant="outlined"
          color="inherit"
          data-testid="discovery-run-shell"
          sx={{ display: { xs: 'none', md: 'inline-flex' }, textTransform: 'none' }}
        >
          {run?.status === 'queued' ? `Discovery: ${waitText(run.waiting_for)}` : `Discovery running${progress}`}
        </Button>
      ) : null}
      <Snackbar
        open={Boolean(notice)}
        autoHideDuration={8000}
        onClose={() => setNotice(null)}
        message={notice}
        action={
          <Button component={Link} href={DISCOVER} color="inherit" size="small" onClick={() => setNotice(null)}>
            Open
          </Button>
        }
      />
    </>
  );
}
