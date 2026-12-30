import { Box, Typography } from '@mui/material';

/** An amount in a table cell, with the reason it differs from the calculated figure on a second line. */
export function NotedAmount({ amount, note }: { amount: string; note: string | null }) {
  return (
    <Box sx={{ lineHeight: 1.2, minWidth: 0, textAlign: 'left' }}>
      <Typography variant="body2" color="inherit" noWrap>
        {amount}
      </Typography>
      {note ? (
        <Typography variant="caption" color="text.secondary" noWrap display="block" title={note}>
          {note}
        </Typography>
      ) : null}
    </Box>
  );
}
