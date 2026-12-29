'use client';

import { Button, Dialog, DialogActions, DialogContent, DialogTitle, useMediaQuery, useTheme } from '@mui/material';

import { QuarterValuesPanel } from '@/features/commercial-planner/QuarterValuesPanel';
import { quarterOf } from '@/features/promotions-funding/reservation';

type Props = { periodStart?: string; customerId?: number; onClose: () => void };

/** The quarter's cost and reserve file, from the line-up. Saves for the whole quarter unless a customer is chosen. */
export function LineupValuesDialog({ periodStart, customerId, onClose }: Props) {
  const phone = useMediaQuery(useTheme().breakpoints.down('sm'));
  return (
    <Dialog open onClose={onClose} fullWidth maxWidth="md" fullScreen={phone} data-testid="lineup-values-dialog">
      <DialogTitle>Costs and reserves</DialogTitle>
      {/* Room for the field labels, which sit on the top edge. */}
      <DialogContent sx={{ '&&': { pt: 1 } }}>
        <QuarterValuesPanel quarter={periodStart ? quarterOf(periodStart) : null} onlyCustomerId={customerId} />
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>Close</Button>
      </DialogActions>
    </Dialog>
  );
}
