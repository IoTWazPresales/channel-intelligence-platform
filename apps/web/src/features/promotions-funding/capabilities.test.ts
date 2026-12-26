import { describe, expect, it } from 'vitest';

import { PLANNER_CAPABILITIES } from './capabilities';

describe('PLANNER_CAPABILITIES', () => {
  it('names its real inputs and does not claim lineup, forecast or deliveries', () => {
    const propose = PLANNER_CAPABILITIES[0];
    const evidence = PLANNER_CAPABILITIES[3];
    expect(propose.state).toBe('partial');
    expect(evidence.state).toBe('live');
    const text = `${propose.label} ${propose.note} ${evidence.label} ${evidence.note}`;
    expect(text).toMatch(/sell-through run rate/);
    expect(propose.note).toMatch(/reported stock/);
    expect(propose.note).toMatch(/cover target/);
    expect(propose.note).toMatch(/sell-through MAC/);
    expect(propose.note).toMatch(/past promotions/);
    expect(evidence.note).toMatch(/price and quantity with a range/);
    expect(evidence.note).toMatch(/Deliveries before the start are not counted yet/);
    expect(evidence.note).toMatch(/suggested cost/);
    expect(evidence.note).not.toMatch(/reported stock/);
    expect(text).not.toMatch(/lineup/i);
    expect(text).not.toMatch(/forecast/i);
  });
});
