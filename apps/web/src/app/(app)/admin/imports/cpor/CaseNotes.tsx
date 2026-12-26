'use client';

import { Typography } from '@mui/material';

const SHOWN = 200;

/** Plain notes per case, closed until asked for. Renders nothing when there are none. */
export function CaseNotes({ title, notes }: { title: string; notes?: Record<string, string[]> }) {
  const cases = Object.entries(notes ?? {});
  if (!cases.length) return null;
  return (
    <details>
      <summary>
        {title} ({cases.length})
      </summary>
      {cases.slice(0, SHOWN).map(([code, lines]) => (
        <Typography variant="body2" key={code}>
          {code}: {lines.join(' ')}
        </Typography>
      ))}
      {cases.length > SHOWN ? (
        <Typography variant="body2">
          The first {SHOWN} of {cases.length} are shown.
        </Typography>
      ) : null}
    </details>
  );
}
