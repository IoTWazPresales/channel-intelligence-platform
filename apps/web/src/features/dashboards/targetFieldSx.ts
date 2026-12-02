import type { SxProps, Theme } from '@mui/material/styles';

/**
 * The target builder's field geometry, from the reference form (`docs/design/dashboard-v2/targets-builder.html`
 * `label`, `input`, `select`, `.help`): the label sits above the field (11px / 600, secondary), the field is 39px with an
 * 8px radius on the elevated surface, and the help text is 10px. Scoped to this form with `sx`; the theme's own
 * 34px controls elsewhere are unchanged.
 */
export const targetFieldSx: SxProps<Theme> = {
  '& .MuiInputLabel-root': {
    position: 'static',
    transform: 'none',
    maxWidth: '100%',
    mb: 0.6,
    fontSize: 11,
    fontWeight: 600,
    lineHeight: 1.45,
    color: 'text.secondary',
    '&.Mui-focused, &.Mui-error': { color: 'text.secondary' },
  },
  '& .MuiOutlinedInput-root': { minHeight: 39, borderRadius: '8px', bgcolor: 'background.elevated' },
  '& .MuiOutlinedInput-input': { py: '9px', px: '10px' },
  '& .MuiOutlinedInput-notchedOutline': { top: 0, borderColor: 'divider', '& legend': { display: 'none' } },
  '& .MuiFormHelperText-root': { mx: 0, mt: 0.6, fontSize: 10, lineHeight: 1.45 },
};
