import type { CompareMode, DefinitionV2 } from './builder/types';

/**
 * At-risk bands from the target builder mock-up. They are choices on the form, not a tenant
 * setting. The saved field is the existing `risk_margin` amount (percent of the target).
 */
export const AT_RISK_PERCENTS = [10, 5, 0] as const;

export type TargetDraft = {
  title: string;
  measureId: string;
  direction: 'at_least' | 'at_most';
  value: string;
  from: string;
  to: string;
  marginPercent: (typeof AT_RISK_PERCENTS)[number];
  /** This tile's comparison. The dashboard bar does not choose it. */
  compare: CompareMode;
};

export type TargetBands = {
  good: string;
  risk: string;
  behind: string;
  riskMargin: number;
};

export type PreparedTarget =
  | { ok: false; error: string }
  | { ok: true; definition: DefinitionV2; bands: TargetBands };

/** A widget definition the dashboard already stores. No second query and no new field. */
export function prepareTarget(draft: TargetDraft, unit: string | null, fmt: (n: number) => string): PreparedTarget {
  const title = draft.title.trim();
  if (!title) return { ok: false, error: 'Enter a title.' };
  if (!draft.measureId) return { ok: false, error: 'Choose a measure.' };
  const value = Number(draft.value);
  if (draft.value.trim() === '' || !Number.isFinite(value)) return { ok: false, error: 'Enter a finite target.' };
  if (!draft.from || !draft.to || draft.from > draft.to) return { ok: false, error: 'Enter a valid date range.' };
  const riskMargin = (Math.abs(value) * draft.marginPercent) / 100;
  const unitWord = unit ? ` ${unit}` : '';
  const atLeast = draft.direction === 'at_least';
  const boundary = atLeast ? value - riskMargin : value + riskMargin;
  const good = `${atLeast ? 'At least' : 'At most'} ${fmt(value)}${unitWord}`;
  const risk =
    riskMargin === 0
      ? 'No at-risk band'
      : atLeast
        ? `${fmt(boundary)} to under ${fmt(value)}${unitWord}`
        : `Above ${fmt(value)} up to ${fmt(boundary)}${unitWord}`;
  const behind = `${atLeast ? 'Below' : 'Above'} ${fmt(riskMargin === 0 ? value : boundary)}${unitWord}`;
  const definition: DefinitionV2 = {
    v: 1,
    query: { measures: [draft.measureId] },
    display: {
      target: {
        value,
        direction: draft.direction,
        period: { from: draft.from, to: draft.to },
        ...(riskMargin > 0 ? { risk_margin: riskMargin } : {}),
      },
      kpi: { compare: draft.compare !== 'none', sparkline: true, mode: draft.compare },
    },
  };
  return { ok: true, definition, bands: { good, risk, behind, riskMargin } };
}
