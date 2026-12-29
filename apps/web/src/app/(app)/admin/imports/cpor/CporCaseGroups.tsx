'use client';

import { Box, Chip, Link, Stack, Typography } from '@mui/material';
import NextLink from 'next/link';

import {
  describeBlockReason,
  type CporCaseCheckGroup,
  type CporHistoricalSummary,
} from './cporHistoricalSteward.config';

const SHOWN = 100;

const GROUPS = [
  { id: 'loaded', label: 'Loaded', help: 'In CIP already' },
  { id: 'update', label: 'Loaded, ready to update', help: 'Apply sets these to settled' },
  { id: 'ready', label: 'Ready, not loaded yet', help: 'Apply loads these' },
  { id: 'held', label: 'Held', help: 'Cannot load yet' },
] as const;

/** Every case of the file is in one of these. */
export function CporCaseGroups({ summary }: { summary: CporHistoricalSummary }) {
  const count = { loaded: summary.cases_loaded ?? 0, update: summary.cases_to_update ?? 0, ready: summary.cases_ready, held: summary.cases_blocked };
  return (
    <Stack direction={{ xs: 'column', sm: 'row' }} spacing={{ xs: 1, sm: 4 }} data-testid="cpor-case-groups" sx={{ mb: 1 }}>
      {GROUPS.filter((g) => g.id !== 'update' || count.update > 0).map((g) => (
        <Box key={g.id} data-testid={`cpor-cases-${g.id}`}>
          <Typography variant="body2">{g.label}</Typography>
          <Typography variant="h6" component="p">{count[g.id].toLocaleString('en-US')}</Typography>
          <Typography variant="caption" color="text.secondary">{g.help}</Typography>
        </Box>
      ))}
    </Stack>
  );
}

/** Why cases are held, by reason. */
export function CporHeldReasons({ summary }: { summary: CporHistoricalSummary }) {
  if (!summary.cases_blocked || !summary.case_blockers) return null;
  return (
    <details data-testid="cpor-held-reasons">
      <summary>Why cases are held (a case can have several reasons)</summary>
      {Object.entries(summary.case_blockers).map(([reason, codes]) => (
        <Box component="details" key={reason} sx={{ pl: 2 }}>
          <summary>{describeBlockReason(reason)} ({codes.length})</summary>
          {codes.map((code) => (
            <Typography variant="body2" key={code}>
              {code}
              {summary.held_notes?.[code] ? `: ${summary.held_notes[code].join(' ')}` : ''}
            </Typography>
          ))}
        </Box>
      ))}
    </details>
  );
}

/** Cases to look at, one line per reason. The cases of a reason open on request. */
export function CporCaseChecks({ title, groups }: { title: string; groups?: CporCaseCheckGroup[] }) {
  if (!groups?.length) return null;
  return (
    <Box data-testid="cpor-case-checks" sx={{ mt: 1 }}>
      <Typography variant="subtitle2" component="h3">{title}</Typography>
      <Typography variant="caption" color="text.secondary">A case can have more than one reason.</Typography>
      {groups.map((g) => (
        <Box component="details" key={g.reason} data-testid={`cpor-check-${g.reason}`} sx={{ py: 0.75 }}>
          <Box component="summary" sx={{ cursor: 'pointer' }}>
            {g.title} ({g.case_count.toLocaleString('en-US')}){' '}
            <Chip
              size="small"
              color={g.decide ? 'warning' : 'default'}
              variant={g.decide ? 'filled' : 'outlined'}
              label={g.decide ? 'Needs a decision' : 'Information only'}
            />
            {g.decide ? (
              <Typography variant="body2" component="span" sx={{ display: 'block', pl: 2 }}>{g.decide}</Typography>
            ) : null}
          </Box>
          <Box sx={{ maxHeight: 320, overflowY: 'auto', pl: 2, pt: 0.5 }} tabIndex={0} role="group" aria-label={`Cases: ${g.title}`}>
            {g.cases.slice(0, SHOWN).map((c) => (
              <Typography variant="body2" key={c.case_code} sx={{ overflowWrap: 'anywhere' }}>
                {c.case_id != null ? (
                  <Link component={NextLink} href={`/commercial-planner/cpor-cases/${c.case_id}`}>{c.case_code}</Link>
                ) : (
                  c.case_code
                )}
                : {c.notes.join(' ')}
              </Typography>
            ))}
            {g.cases.length > SHOWN ? (
              <Typography variant="body2">The first {SHOWN} of {g.cases.length} are shown.</Typography>
            ) : null}
          </Box>
        </Box>
      ))}
    </Box>
  );
}
