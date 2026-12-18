'use client';

import { Alert, AlertTitle, Typography } from '@mui/material';

export type MergeKeyCollision = { table: string; column: string; unique_key: string; rows: number; reason: string };
export type MergeDerivedReplaced = { table: string; rows: number; reason: string };
export type MergeLoserPlan = {
  customer_id: number;
  customer_name?: string | null;
  fk_breakdown: { label: string; count: number }[];
  rows_to_move?: number;
  derived_replaced?: MergeDerivedReplaced[];
  key_collisions?: MergeKeyCollision[];
};
export type MergePreviewBlock = {
  blocked?: boolean;
  blocked_reasons?: string[];
  loser_plans?: MergeLoserPlan[];
};

/** True when the preview found rows the merge would have to overwrite: Confirm stays off. */
export function mergeBlocked(preview: MergePreviewBlock | null | undefined): boolean {
  return Boolean(preview?.blocked);
}

/**
 * What a merge preview means for the steward: blocked rows (per customer and table, with the reason)
 * and derived rows that are replaced and recomputed for the keeper. Shown inside the merge dialog.
 */
export function MergePreviewNotices({ preview }: { preview: MergePreviewBlock | null | undefined }) {
  if (!preview) return null;
  const plans = preview.loser_plans ?? [];
  const collisions = plans.flatMap((p) =>
    (p.key_collisions ?? []).map((c) => ({
      ...c,
      customer: p.customer_name ?? String(p.customer_id),
      customerId: p.customer_id,
    })),
  );
  const derived = plans.flatMap((p) => p.derived_replaced ?? []);
  const derivedRows = derived.reduce((n, d) => n + (d.rows ?? 0), 0);
  return (
    <>
      {preview.blocked ? (
        <Alert severity="error" data-testid="merge-blocked">
          <AlertTitle>This merge is blocked. Nothing will change.</AlertTitle>
          <Typography variant="body2" component="ul" sx={{ m: 0, pl: 2.5 }}>
            {collisions.map((c, index) => (
              <li key={`${c.customerId}-${c.table}-${c.unique_key}-${index}`}>
                {c.customer}: {c.reason}
              </li>
            ))}
          </Typography>
        </Alert>
      ) : null}
      {derivedRows > 0 ? (
        <Alert severity="info" variant="outlined" data-testid="merge-derived">
          {derivedRows} forecast and velocity row{derivedRows === 1 ? '' : 's'} from the merged customers{' '}
          {derivedRows === 1 ? 'is' : 'are'} not moved: the keeper&apos;s forecasts are recomputed after the merge.
        </Alert>
      ) : null}
    </>
  );
}
