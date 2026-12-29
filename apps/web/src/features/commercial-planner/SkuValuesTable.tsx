'use client';

import { Button, Table, TableBody, TableCell, TableContainer, TableHead, TableRow } from '@mui/material';

import { showValue, type SkuValues } from './quarterValues';

type Props = { rows: SkuValues[]; showProduct?: boolean; onEdit: (row: SkuValues) => void; onRemove?: (row: SkuValues) => void };

/** Saved values, one row per product, quarter and customer. */
export function SkuValuesTable({ rows, showProduct = false, onEdit, onRemove }: Props) {
  return (
    <TableContainer>
      <Table size="small">
        <TableHead>
          <TableRow>
            {showProduct ? <TableCell>Product</TableCell> : null}
            <TableCell>Quarter</TableCell>
            <TableCell>Customer</TableCell>
            <TableCell>PM cost</TableCell>
            <TableCell>Landed cost</TableCell>
            <TableCell>Exchange rate</TableCell>
            <TableCell>VAT</TableCell>
            <TableCell>Reserve</TableCell>
            <TableCell>Promotion share</TableCell>
            <TableCell />
          </TableRow>
        </TableHead>
        <TableBody>
          {rows.map((r) => (
            <TableRow key={r.id}>
              {showProduct ? (
                <TableCell>
                  {r.product_sku} - {r.product_name}
                </TableCell>
              ) : null}
              <TableCell>{r.period_label ?? 'No quarter'}</TableCell>
              <TableCell>{r.customer_name ?? 'All'}</TableCell>
              <TableCell>{showValue('controlled_cost_amount', r.controlled_cost_amount, r.controlled_cost_currency_code)}</TableCell>
              <TableCell>{showValue('landed_cost_amount', r.landed_cost_amount, r.controlled_cost_currency_code)}</TableCell>
              <TableCell>{showValue('fx', r.fx_plan_currency_per_cost_currency)}</TableCell>
              <TableCell>{showValue('vat_rate_pct', r.vat_rate_pct)}</TableCell>
              <TableCell>{showValue('reserve_total_pct', r.reserve_total_pct)}</TableCell>
              <TableCell>{showValue('promo_reserve_split_pct', r.promo_reserve_split_pct)}</TableCell>
              <TableCell align="right" sx={{ whiteSpace: 'nowrap' }}>
                <Button size="small" onClick={() => onEdit(r)}>
                  {r.period_label ? 'Edit' : 'Set for a quarter'}
                </Button>
                {onRemove ? (
                  <Button size="small" color="error" onClick={() => onRemove(r)}>
                    Remove
                  </Button>
                ) : null}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </TableContainer>
  );
}
