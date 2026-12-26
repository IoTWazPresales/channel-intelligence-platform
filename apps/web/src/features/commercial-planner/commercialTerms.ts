/** Commercial terms: the proposal contract, its wording, and reading a typed rate. */

export type TermProposal = {
  value: number | null;
  basis: 'leading_value' | 'last_case' | 'last_lineup' | 'observed_stock_cover' | null;
  note: 'no_evidence' | 'few_deals' | 'varies_by_deal' | null;
  values?: { value: number; deals: number; lines: number }[];
  deals?: number;
  lines?: number;
  from?: string | null;
  to?: string | null;
  last?: { value: number; label: string; date: string; kind: 'case' | 'lineup' } | null;
  /** Cover only: the range held, in weeks, over `weeks` reported weeks. */
  low?: number;
  high?: number;
  weeks?: number;
};

export type CustomerTermField = 'customer_margin_pct' | 'customer_rebate_pct' | 'target_cover_weeks';

export type CustomerTermProposal = {
  customer_id: number;
  customer_code: string;
  customer_name: string;
  term_id: number | null;
  saved: Record<CustomerTermField, number | null>;
  proposed: Record<CustomerTermField, TermProposal>;
};

export type DistributorTermProposal = {
  distributor_id: number;
  distributor_code: string;
  distributor_name: string;
  term_id: number | null;
  saved: { distributor_margin_pct: number | null };
  proposed: { distributor_margin_pct: TermProposal };
};

export type TermProposals = { customers: CustomerTermProposal[]; distributors: DistributorTermProposal[] };

export const TERM_PROPOSALS_URL = '/api/v1/commercial-planner/term-proposals';
export const TERM_PROPOSALS_KEY = ['commercial-planner', 'term-proposals'] as const;

/** Margin and rebate together must leave something of the price (same limit as the API). */
export const MAX_MARGIN_PLUS_REBATE = 0.92;

/** A typed number, or `null` when the field is blank or unreadable. Blank is unknown, never 0. */
export function typedNumber(text: string): number | null {
  if (text.trim() === '') return null;
  const value = Number(text);
  return Number.isFinite(value) ? value : null;
}

/** A typed rate as a fraction of 1, or `null` when it is blank, unreadable or out of range. */
export function typedRate(text: string): number | null {
  const value = typedNumber(text);
  return value != null && value >= 0 && value < 1 ? value : null;
}

export function rateText(value: number): string {
  return `${Number((value * 100).toFixed(2))}%`;
}

export function weeksText(value: number): string {
  return `${Number(value.toFixed(1))} weeks`;
}

/** Where a proposed rate comes from, in one or two sentences. */
export function rateEvidence(p: TermProposal | undefined): string {
  if (!p || p.value == null || !p.deals) {
    return 'No evidence in your cases or line-ups. Leave it empty until you know it.';
  }
  const seen = (p.values ?? [])
    .map((v) => `${rateText(v.value)} on ${v.deals} deal${v.deals === 1 ? '' : 's'}`)
    .join(', ');
  const span = p.from && p.to ? ` (${p.from} to ${p.to})` : '';
  if (p.basis === 'leading_value') return `Usual rate over ${p.deals} deals${span}: ${seen}.`;
  const last = p.last
    ? `Last ${p.last.kind === 'case' ? 'similar case' : 'line-up'}: ${rateText(p.last.value)} (${p.last.label}, ${p.last.date}).`
    : '';
  const lead = p.note === 'varies_by_deal' ? 'Varies deal by deal.' : `Only ${p.deals} deal${p.deals === 1 ? '' : 's'} on file.`;
  return `${lead} ${last} Seen: ${seen}.`;
}

export function coverEvidence(p: TermProposal | undefined): string {
  if (!p || p.value == null) return 'Not enough reported stock and sales to work out cover. Leave it empty until you know it.';
  return `Held ${p.low} to ${p.high} weeks over ${p.weeks} reported weeks to ${p.to}. This is what they held, not a target anyone set.`;
}
