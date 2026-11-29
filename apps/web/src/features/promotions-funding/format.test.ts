import { describe, expect, it } from 'vitest';

import { fmtCompact } from './format';

describe('fmtCompact (I1 display grain)', () => {
  it('rounds line-sum 368640 to R369k and the stale list figure 486400 to R486k', () => {
    expect(fmtCompact(368_640, 'ZAR')).toBe('R369k');
    expect(fmtCompact(486_400, 'ZAR')).toBe('R486k');
    expect(fmtCompact(368_640, 'ZAR')).not.toBe(fmtCompact(486_400, 'ZAR'));
  });

  it('does not throw or invent a currency when the code is missing', () => {
    expect(fmtCompact(1_200_000, null)).toBe('1.2m');
    expect(fmtCompact(1_200_000)).toBe('1.2m');
    expect(fmtCompact(486_400, null)).not.toMatch(/R|ZAR|\$/);
  });
});
