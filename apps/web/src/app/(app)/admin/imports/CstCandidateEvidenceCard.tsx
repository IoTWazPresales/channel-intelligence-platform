'use client';

// Evaluated DsiProductResolutionEvidenceCard (dsi/): its context is DSI staging per distributor and
// month for one token, with no per-product rows; this card shows, per candidate product, this
// customer's shipments by month and whether the product was current in the rows' periods.

import { Alert, Box, Chip, Stack, Typography } from '@mui/material';

import type { CstCandidateEvidence, CstCandidateEvidenceProduct } from './cstImportSteward.config';

const REASON_LABELS: Record<string, string> = {
  catalogue_prefix: 'Product Master identifier at the start of the token',
  learned_trailer: "Learned ending for this customer, the rest matches exactly",
  customer_article_alias: "This customer's confirmed alias",
  exact_key_collision: 'Exact match on several products',
  item_code: 'Exact SKU / item code',
  part_number: 'Exact part number',
  ean: 'Exact EAN',
  upc: 'Exact UPC',
  sales_model_name: 'Exact sales model',
  identifier_match_barcode_differs: "The row's identifiers name this product; its catalogue barcode differs from the file's",
  identifier_shortlist: "Products the row's identifiers could be",
};

const FIELD_LABELS: Record<string, string> = {
  item_code: 'SKU / item code',
  part_number: 'part number',
  sales_model_name: 'sales model',
  ean: 'EAN',
  upc: 'UPC',
};

/** "catalogue_prefix:part_number" → a readable reason; twin picks name how the twin was chosen. */
export function matchReasonLabel(reason: string | null | undefined): string {
  if (!reason) return '';
  const [head, ...rest] = reason.split(':');
  const base = REASON_LABELS[head] ?? head;
  const twin = rest.find((r) => r.startsWith('twin_'));
  const field = rest.find((r) => !r.startsWith('twin_'));
  const parts = [base];
  if (field && head !== 'exact_key_collision') parts.push(`(${FIELD_LABELS[field] ?? field})`);
  if (head === 'exact_key_collision' && field) parts.push(`(${REASON_LABELS[field] ?? field})`);
  if (twin) parts.push(`· twin chosen by ${twin.replace('twin_', '').replace(/_/g, ' ')}`);
  return parts.join(' ');
}

function currentLabel(p: CstCandidateEvidenceProduct): { label: string; color: 'success' | 'warning' | 'default' } {
  if (p.current_in_period === true) return { label: 'Current', color: 'success' };
  if (p.current_in_period === false) return { label: 'Not current', color: 'warning' };
  return { label: 'Unknown', color: 'default' };
}

function monthsText(byMonth: Record<string, number>): string {
  return Object.entries(byMonth)
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([m, n]) => `${m}: ${Number(n).toLocaleString()}`)
    .join(' · ');
}

/** The match (reason, matched identifier, leftover) for the candidate. */
export function CstCandidateMatchSummary({ evidence }: { evidence: CstCandidateEvidence }) {
  const m = evidence.match;
  if (!m?.reason) return null;
  return (
    <Box sx={{ border: 1, borderColor: 'divider', borderRadius: 1, p: 1.5 }} data-testid="cst-import-match-summary">
      <Typography variant="subtitle2">Why this is suggested</Typography>
      <Typography variant="body2" data-testid="cst-import-match-reason">
        {matchReasonLabel(m.reason)}
      </Typography>
      {m.matched_identifier ? (
        <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap sx={{ mt: 0.5 }}>
          <Typography variant="body2">
            Matched <strong>{m.matched_identifier}</strong>
          </Typography>
          {m.leftover ? (
            <Chip
              size="small"
              variant="outlined"
              color={m.learned_trailer ? 'success' : 'warning'}
              label={`Left over: ${m.leftover}`}
              data-testid="cst-import-match-leftover"
            />
          ) : null}
        </Stack>
      ) : null}
      {m.leftover && !m.learned_trailer ? (
        <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.5 }}>
          Mapping it teaches this customer the ending &ldquo;{m.leftover}&rdquo;: later tokens with it are ready when
          the rest matches one product exactly.
        </Typography>
      ) : null}
    </Box>
  );
}

/** Per candidate product: this customer's shipments by month, first and last, and lifecycle fit. */
export function CstCandidateEvidenceCard({ evidence }: { evidence: CstCandidateEvidence }) {
  if (!evidence.products.length) return null;
  const who = evidence.customer_name ?? 'this customer';
  const period =
    evidence.period_from && evidence.period_to
      ? evidence.period_from === evidence.period_to
        ? evidence.period_from
        : `${evidence.period_from} to ${evidence.period_to}`
      : null;
  return (
    <Stack spacing={1} data-testid="cst-import-evidence-card">
      <Typography variant="subtitle2">Evidence for {who}</Typography>
      {period ? (
        <Typography variant="caption" color="text.secondary">
          Rows reported for {period}
        </Typography>
      ) : null}
      {/* One block per product: the drawer is narrow (40% of the row, or the full width of a phone). */}
      <Stack spacing={1}>
        {evidence.products.map((p) => {
          const cur = currentLabel(p);
          const months = monthsText(p.shipments.by_month);
          return (
            <Box
              key={p.product_id}
              data-testid={`cst-import-evidence-${p.product_id}`}
              sx={{ border: 1, borderColor: 'divider', borderRadius: 1, p: 1.25 }}
            >
              <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
                <Typography variant="body2" sx={{ fontWeight: 600, wordBreak: 'break-word' }}>
                  {p.sku || p.product_id}
                </Typography>
                {p.suggested ? <Chip size="small" label="Suggested" variant="outlined" color="primary" /> : null}
                <Chip size="small" color={cur.color} label={cur.label} title={p.current_reason} />
              </Stack>
              <Typography variant="caption" color="text.secondary" component="div">
                {p.current_reason}
              </Typography>
              {months ? (
                <Typography variant="body2" component="div" sx={{ mt: 0.75 }}>
                  <Box component="span" sx={{ color: 'text.secondary' }}>
                    Shipped to {who}, by month:{' '}
                  </Box>
                  {months}
                </Typography>
              ) : (
                <Typography variant="body2" color="text.secondary" component="div" sx={{ mt: 0.75 }}>
                  No shipments to {who}
                </Typography>
              )}
              <Typography variant="body2" component="div">
                <Box component="span" sx={{ color: 'text.secondary' }}>
                  First{' '}
                </Box>
                {p.shipments.first ?? '—'}
                <Box component="span" sx={{ color: 'text.secondary' }}>
                  {' '}
                  · Last{' '}
                </Box>
                {p.shipments.last ?? '—'}
              </Typography>
            </Box>
          );
        })}
      </Stack>
      {evidence.products.every((p) => !Object.keys(p.shipments.by_month).length) ? (
        <Alert severity="info" variant="outlined">
          None of these products shows a shipment resolved to {who}; the shipment evidence cannot separate them.
        </Alert>
      ) : null}
    </Stack>
  );
}
