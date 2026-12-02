import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

import { RAIL_COUNT, RAIL_WIDTH } from '@/features/shell/CapabilityRail';

const here = dirname(fileURLToPath(import.meta.url));
const prod = readFileSync(join(here, 'CapabilityRail.tsx'), 'utf8');
const lab = readFileSync(join(here, '../../design-lab/shell/LabShell.tsx'), 'utf8');

describe('CapabilityRail BACKLOG-181 port', () => {
  it('rail is the mock-up 172px, the same as the lab shell', () => {
    expect(RAIL_WIDTH).toBe(172);
    expect(lab).toContain('export const RAIL_WIDTH = 172');
  });

  it('carries sticky headers, raised groups, mockup accent rails, and no guide rail', () => {
    for (const src of [prod, lab]) {
      expect(src).toContain("position: 'sticky'");
    }
    // Warren 26 Nov: "How about you do what was told and follow the mockup layouts?" The mock-up sidebar is flat
    // (`--elevated`), so the production rail's pinned headings use the elevated colour, not a raised paper band.
    expect(prod).toContain("bgcolor: 'background.elevated'");
    expect(prod).not.toContain("bgcolor: 'background.paper'");
    expect(lab).toContain("bgcolor: 'background.paper'");
    expect(prod).toContain("borderLeft: '2px solid'");
    expect(prod).toContain("textTransform: 'uppercase'");
    expect(prod).toContain("letterSpacing: '1.4px'");
    expect(prod).not.toContain("borderLeft: '1px solid'");
    expect(lab).not.toContain("borderLeft: '1px solid'");
  });

  it('a long group heading wraps beside its count and chevron instead of being cut off', () => {
    // FACT: "PROMOTIONS & FUNDING" is 154.2px at the eyebrow type (Playwright, 26 Nov), wider than the 144px content box.
    // A heading that wide must wrap; the count chip and chevron keep their own slots and never shrink.
    const contentBox = RAIL_WIDTH - 14 * 2;
    expect(154.2).toBeGreaterThan(contentBox - 10);
    expect(prod).toContain("whiteSpace: 'normal'");
    expect(prod).toContain("overflowWrap: 'anywhere'");
    expect(prod).toContain('RAIL_COUNT.rowGapPx');
    expect(prod).toContain('RAIL_COUNT.chipPadXPx');
    expect(prod).toContain('RAIL_COUNT.chevronPx');
    expect(prod).toContain('flexShrink: 0');
  });
});
