import { describe, expect, it } from 'vitest';

import {
  buildAutoBaseline,
  buildCumulativeStewardPayload,
  collectPendingStewardDeltas,
  hasPendingStewardDeltas,
  refreshAutoBaseline,
} from './lineupBackfillStewardOverrides';

const proposals = [
  {
    proposal_key: 'f0:Sheet1:NB:2025 Q1',
    period_label: '2025 Q1',
    business_unit: 'NB',
  },
  {
    proposal_key: 'f1:Sheet1:NR:unknown',
    period_label: null,
    business_unit: 'NR',
  },
];

describe('lineupBackfillStewardOverrides', () => {
  it('builds cumulative payload from auto baseline across multiple steward passes', () => {
    const baseline = buildAutoBaseline(proposals);

    const afterFixA = buildCumulativeStewardPayload(
      proposals,
      { [proposals[0].proposal_key]: '2025 Q1', [proposals[1].proposal_key]: '2026 Q1' },
      { [proposals[0].proposal_key]: 'NB', [proposals[1].proposal_key]: 'NR' },
      baseline,
    );
    expect(afterFixA[proposals[1].proposal_key]).toEqual({ period_label: '2026 Q1' });

    const proposalsAfterRerun = [
      { ...proposals[0] },
      { ...proposals[1], period_label: '2026 Q1' },
    ];
    const afterFixB = buildCumulativeStewardPayload(
      proposalsAfterRerun,
      {
        [proposals[0].proposal_key]: '2025 Q1',
        [proposals[1].proposal_key]: '2026 Q1',
      },
      {
        [proposals[0].proposal_key]: 'PF',
        [proposals[1].proposal_key]: 'NR',
      },
      baseline,
    );
    expect(afterFixB[proposals[0].proposal_key]).toEqual({ business_unit: 'PF' });
    expect(afterFixB[proposals[1].proposal_key]).toEqual({ period_label: '2026 Q1' });
  });

  it('does not send a unit back that was worked out again after a changed period', () => {
    const [first] = proposals;
    const key = first.proposal_key;
    const sent = { [key]: { period_label: '2025 Q2' } };
    // The server worked out NR for the new period; the screen shows it.
    const after = [{ ...first, period_label: '2025 Q2', business_unit: 'NR' }];
    const baseline = refreshAutoBaseline(buildAutoBaseline([first]), after, sent);
    expect(buildCumulativeStewardPayload(after, { [key]: '2025 Q3' }, { [key]: 'NR' }, baseline)).toEqual({
      [key]: { period_label: '2025 Q3' },
    });
    // A unit a person chose is sent every time.
    const chosen = { [key]: { period_label: '2025 Q2', business_unit: 'PF' } };
    const shown = [{ ...first, period_label: '2025 Q2', business_unit: 'PF' }];
    const kept = refreshAutoBaseline(buildAutoBaseline([first]), shown, chosen);
    expect(buildCumulativeStewardPayload(shown, { [key]: '2025 Q2' }, { [key]: 'PF' }, kept)).toEqual(chosen);
  });

  it('sends a unit a person picked back to the first one, also after the period changed', () => {
    const [first] = proposals;
    const key = first.proposal_key;
    const baseline = buildAutoBaseline([first]);
    const shown = [{ ...first, period_label: '2025 Q2', business_unit: 'PF' }];
    const back = [shown, { [key]: '2025 Q2' }, { [key]: 'NB' }, baseline] as const;
    expect(buildCumulativeStewardPayload(...back)).toEqual({ [key]: { period_label: '2025 Q2' } });
    expect(buildCumulativeStewardPayload(...back, new Set([key]))).toEqual({
      [key]: { period_label: '2025 Q2', business_unit: 'NB' },
    });
  });

  it('sees an emptied unit as a change that needs a re-run', () => {
    const [first] = proposals;
    const key = first.proposal_key;
    const shown = [{ ...first, business_unit: 'PF' }];
    expect(hasPendingStewardDeltas(shown, { [key]: '2025 Q1' }, { [key]: '' })).toBe(true);
    // Nothing is sent for it, so the unit is worked out again.
    expect(buildCumulativeStewardPayload(shown, { [key]: '2025 Q1' }, { [key]: '' }, buildAutoBaseline([first]))).toEqual({});
  });

  it('detects pending deltas only before re-run', () => {
    const pending = collectPendingStewardDeltas(
      [{ proposal_key: 'a', period_label: 'Q1', business_unit: 'NB' }],
      { a: 'Q2' },
      { a: 'NB' },
    );
    expect(pending.a).toEqual({ period_label: 'Q2' });
    expect(
      hasPendingStewardDeltas(
        [{ proposal_key: 'a', period_label: 'Q2', business_unit: 'NB' }],
        { a: 'Q2' },
        { a: 'NB' },
      ),
    ).toBe(false);
  });
});
