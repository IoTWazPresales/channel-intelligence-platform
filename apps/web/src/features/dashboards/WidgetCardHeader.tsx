'use client';

import { Box, Stack, Typography } from '@mui/material';
import type { ReactNode } from 'react';

/**
 * Widget card frame and heading (approved chart board, 3 Dec 2026).
 * - D1: no divider between heading and chart; the card pads 18px 20px 16px; title 15px / 650; subtitle 12px, secondary.
 * - D3: the tools (move, about, edit, menu) stay hidden until the card is hovered or holds focus, and are always shown on
 *   touch screens (no hover). They stay in the tab order: focusing one shows the whole group.
 */
export const WIDGET_CARD_PADDING = '18px 20px 16px';

/** Spread on the card's root: reveals its tools on hover and while focus is inside it. */
export const revealWidgetToolsSx = {
  '&:hover .widget-card-tools, &:focus-within .widget-card-tools': { opacity: 1 },
} as const;

const toolsSx = {
  flexShrink: 0,
  mt: '-5px',
  mr: '-8px',
  opacity: 0,
  transition: 'opacity 120ms ease-out',
  // A menu opened from the group keeps it visible while focus sits in the menu's popover.
  '&:has([aria-expanded="true"])': { opacity: 1 },
  '@media (hover: none)': { opacity: 1 },
  '@media (prefers-reduced-motion: reduce)': { transition: 'none' },
} as const;

export function WidgetCardHeader({
  id,
  title,
  subtitle,
  tools,
}: {
  id: number | string;
  title: string;
  subtitle?: string;
  /** Move handle, about, edit and menu buttons, in that order. */
  tools?: ReactNode;
}) {
  return (
    <Stack direction="row" alignItems="flex-start" spacing={1} sx={{ mb: 1.25, minWidth: 0 }} data-testid={`dashboard-widget-header-${id}`}>
      <Box sx={{ flex: 1, minWidth: 0 }}>
        <Typography component="h2" noWrap title={title} sx={{ fontSize: 15, fontWeight: 650, lineHeight: 1.35, color: 'text.primary' }}>
          {title}
        </Typography>
        {subtitle ? (
          <Typography
            component="p"
            noWrap
            title={subtitle}
            sx={{ fontSize: 12, lineHeight: 1.4, color: 'text.secondary', mt: 0.25 }}
            data-testid={`dashboard-widget-subtitle-${id}`}
          >
            {subtitle}
          </Typography>
        ) : null}
      </Box>
      {tools ? (
        <Stack direction="row" alignItems="center" spacing={0.25} className="widget-card-tools" sx={toolsSx} data-testid={`dashboard-widget-tools-${id}`}>
          {tools}
        </Stack>
      ) : null}
    </Stack>
  );
}
