import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

import { RAIL_COUNT, RAIL_WIDTH } from '@/features/shell/CapabilityRail';

const here = dirname(fileURLToPath(import.meta.url));
const prod = readFileSync(join(here, 'CapabilityRail.tsx'), 'utf8');
const lab = readFileSync(join(here, '../../design-lab/shell/LabShell.tsx'), 'utf8');

describe('CapabilityRail BACKLOG-181 port', () => {
  it('rail is 222px, measured so the longest heading, its count and chevron fit; the lab mock-up keeps 208px', () => {
    expect(RAIL_WIDTH).toBe(222);
    expect(lab).toContain('export const RAIL_WIDTH = 208');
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
    expect(prod).toContain("letterSpacing: '0.4px'");
    expect(prod).not.toContain("borderLeft: '1px solid'");
    expect(lab).not.toContain("borderLeft: '1px solid'");
  });

  it('a group heading stays on one line with the count beside it', () => {
    // "PROMOTIONS & FUNDING" is 154.2px at the old 1.4px tracking. 0.4px tracking and a 208px rail
    // leave the heading and its count on one line (content box is the rail minus 14px padding each side).
    const contentBox = RAIL_WIDTH - 14 * 2;
    expect(contentBox).toBeGreaterThan(154);
    expect(prod).toContain("whiteSpace: 'nowrap'");
    // Home restyle defect 9: a heading is never cut off with an ellipsis; it does not shrink below its own width.
    const heading = prod.slice(prod.indexOf('Never truncated'), prod.indexOf('{d.label}'));
    expect(heading).toContain("flex: '1 0 auto'");
    expect(heading).not.toContain('ellipsis');
    expect(prod).not.toContain("whiteSpace: 'normal'");
    expect(prod).not.toContain("overflowWrap: 'anywhere'");
    expect(prod).toContain('RAIL_COUNT.rowGapPx');
    expect(prod).toContain('RAIL_COUNT.chipPadXPx');
    expect(prod).toContain('RAIL_COUNT.chevronPx');
    expect(prod).toContain('flexShrink: 0');
  });
});
