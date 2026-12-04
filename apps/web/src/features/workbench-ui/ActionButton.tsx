'use client';

import { Button, type ButtonProps } from '@mui/material';
import { alpha } from '@mui/material/styles';
import NextLink from 'next/link';
import type { ReactNode } from 'react';

/**
 * The one tonal action (approved chart board, 3 Dec 2026, F): an action that opens or starts work, such as Needs attention's
 * "Review →". 30px high, a primary-tinted fill, radius 8, the label with an arrow, and a visible focus ring. Navigation
 * that only moves somewhere ("All reports", "Open Stock · Cover") stays a text link, not this.
 */
export function ActionButton({
  children,
  href,
  onClick,
  arrow = true,
  ...rest
}: {
  children: ReactNode;
  /** A route: rendered as a Next link. */
  href?: string;
  onClick?: ButtonProps['onClick'];
  /** Adds " →" after the label (default). */
  arrow?: boolean;
} & Pick<ButtonProps, 'disabled' | 'startIcon' | 'sx'> & { 'aria-label'?: string; 'data-testid'?: string }) {
  const linkProps = href ? { component: NextLink, href } : {};
  return (
    <Button
      {...linkProps}
      {...rest}
      onClick={onClick}
      disableElevation
      data-action-button
      sx={[
        (theme) => {
          const ink = theme.palette.mode === 'light' ? theme.palette.primary.dark : theme.palette.primary.light;
          return {
            height: 30,
            minHeight: 30,
            px: 1.25,
            py: 0,
            borderRadius: '8px',
            fontSize: 12.5,
            fontWeight: 600,
            lineHeight: 1,
            whiteSpace: 'nowrap',
            color: ink,
            bgcolor: alpha(theme.palette.primary.main, theme.palette.mode === 'light' ? 0.1 : 0.18),
            '&:hover': { bgcolor: alpha(theme.palette.primary.main, theme.palette.mode === 'light' ? 0.18 : 0.28) },
            '&:focus-visible': { outline: `2px solid ${theme.palette.primary.main}`, outlineOffset: 2 },
            '&.Mui-disabled': { color: theme.palette.text.disabled, bgcolor: theme.palette.action.disabledBackground },
          };
        },
        ...(Array.isArray(rest.sx) ? rest.sx : rest.sx ? [rest.sx] : []),
      ]}
    >
      {children}
      {arrow ? <span aria-hidden>&nbsp;→</span> : null}
    </Button>
  );
}
