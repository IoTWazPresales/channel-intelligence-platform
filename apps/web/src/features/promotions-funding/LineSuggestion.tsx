'use client';

/** Suggested price and quantity of one planned line: range, evidence, or a plain reason. */

import { Box, Stack, Table, TableBody, TableCell, TableHead, TableRow, Typography } from '@mui/material';

import { fmtInt } from '@/features/promotions-funding/format';
import { KeyValueList } from '@/features/workbench-ui/EntityContextPanel';
import { formatMoneyAmount } from '@/features/settings/moneyFormat';

type Range = { value: number | null; low: number | null; high: number | null };

export type LineIntelligence = {
  version: string;
  price: {
    suggested: number | null;
    low: number | null;
    high: number | null;
    currency: string | null;
    tier: string | null;
    case_count: number;
    regular_price: number | null;
    evidence: string | null;
    empty_reason: string | null;
    limit_note?: string | null;
    rounding_note?: string | null;
    best_tried: { price: number; case_code: string; note: string } | null;
    tried: {
      case_id: number;
      case_code: string;
      price: number;
      from: string;
      to: string;
      uplift: number | null;
      outcome: string;
      several_prices: boolean;
    }[];
  };
  quantity: {
    basis: 'expected_units' | 'stock_to_add' | null;
    expected_units: Range;
    run_rate_only_units: number | null;
    stock_to_add: Range;
    stock_at_start: number | null;
    target_stock: number | null;
    target_cover_weeks: number | null;
    target_cover_source: string | null;
    net_gain_units: number | null;
    run_rate: {
      weekly: number | null;
      weeks_used: number;
      weeks_out_of_stock: number;
      weeks_in_promotion: number;
      as_of: string | null;
    };
    uplift: {
      value: number;
      low: number | null;
      high: number | null;
      results: number;
      reason: string | null;
      steps: { group: string; label: string; results: number; cases: number; median: number | null; most_effect: boolean }[];
    };
    empty_reason: string | null;
    stock_empty_reason: string | null;
  };
  signals: { key: string; state: string; reason: string | null; as_of: string | null }[];
  flags: { key: string; severity: string; text: string; blocks: boolean }[];
};

const OUTCOME: Record<string, string> = {
  sold: 'Sold',
  too_slow: 'Did not clear stock',
  no_sales: 'No sales',
  unknown: 'Not known',
};

export function rangeText(low: number | null, high: number | null, format: (n: number) => string = fmtInt): string | null {
  return low == null || high == null ? null : `${format(low)} to ${format(high)}`;
}

/** Second line of a grid cell: the suggestion and its range, or why there is none. */
export function priceHint(intel: LineIntelligence | null | undefined): string {
  if (!intel) return '';
  const { suggested, low, high, empty_reason } = intel.price;
  if (suggested == null) return empty_reason ?? 'No price evidence';
  return `${fmtInt(suggested)} (${rangeText(low, high) ?? 'no range'})`;
}

export function quantityHint(intel: LineIntelligence | null | undefined): string {
  if (!intel) return '';
  const { basis, expected_units: sell, stock_to_add: add, empty_reason } = intel.quantity;
  if (sell.value == null) return empty_reason ?? 'No sell-through';
  const main = basis === 'stock_to_add' ? add : sell;
  const range = rangeText(main.low, main.high);
  const both = `Sells ${fmtInt(sell.value)}, add ${add.value == null ? 'not known' : fmtInt(add.value)}`;
  return range ? `${both} (${range})` : both;
}

function Heading({ children }: { children: string }) {
  return (
    <Typography
      component="h3"
      variant="caption"
      color="text.secondary"
      sx={{ textTransform: 'uppercase', letterSpacing: '0.06em' }}
    >
      {children}
    </Typography>
  );
}

function Note({ children }: { children: React.ReactNode }) {
  return (
    <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 0.75 }}>
      {children}
    </Typography>
  );
}

function Main({ value, range, testId }: { value: string; range: string | null; testId: string }) {
  return (
    <Stack direction="row" spacing={1} alignItems="baseline" flexWrap="wrap" useFlexGap data-testid={testId} sx={{ my: 0.5 }}>
      <Typography variant="h6" component="p">
        {value}
      </Typography>
      <Typography variant="body2" color="text.secondary">
        {range ?? 'No range yet'}
      </Typography>
    </Stack>
  );
}

export function LineSuggestion({ intel, currency }: { intel: LineIntelligence; currency: string | null }) {
  const { price, quantity } = intel;
  const money = (n: number | null) => formatMoneyAmount(n, price.currency ?? currency, { digits: 0 });
  const { expected_units: sell, stock_to_add: add, run_rate: rate, uplift } = quantity;
  const leftOut = [
    rate.weeks_out_of_stock ? `${rate.weeks_out_of_stock} out of stock` : null,
    rate.weeks_in_promotion ? `${rate.weeks_in_promotion} in a promotion` : null,
  ].filter(Boolean);
  const chosen =
    quantity.basis === 'stock_to_add'
      ? 'A stock promotion uses stock to add.'
      : quantity.basis === 'expected_units'
        ? 'A Sell-Through promotion uses expected units.'
        : 'This promotion type has no automatic quantity. Choose one.';
  return (
    <Stack spacing={2.5} data-testid="line-suggestion">
      <Box>
        <Heading>Suggested price</Heading>
        {price.suggested == null ? (
          <Typography variant="body2" data-testid="suggested-price" sx={{ my: 0.5 }}>
            {price.empty_reason ?? 'No price evidence'}
          </Typography>
        ) : (
          <Main
            testId="suggested-price"
            value={money(price.suggested)}
            range={rangeText(price.low, price.high, (n) => money(n))}
          />
        )}
        {price.evidence ? <Note>{price.evidence}. Including VAT.</Note> : null}
        {price.rounding_note ? <Note>{price.rounding_note}.</Note> : null}
        {price.limit_note ? <Note>{price.limit_note}.</Note> : null}
        {price.best_tried ? (
          <Note>
            {price.best_tried.note}: {money(price.best_tried.price)} on {price.best_tried.case_code}
          </Note>
        ) : null}
        {price.tried.length ? (
          <Box sx={{ overflowX: 'auto', mt: 1 }}>
            <Table size="small" sx={{ '& .MuiTableCell-root': { px: 1 } }} aria-label="Prices tried in the last 12 months" data-testid="tried-prices">
              <TableHead>
                <TableRow>
                  <TableCell>Price tried</TableCell>
                  <TableCell>From</TableCell>
                  <TableCell>Uplift</TableCell>
                  <TableCell>Result</TableCell>
                </TableRow>
              </TableHead>
              <TableBody>
                {price.tried.map((row) => (
                  <TableRow key={`${row.case_id}:${row.price}`} title={row.case_code}>
                    <TableCell>
                      {money(row.price)}
                      {row.several_prices ? ' *' : ''}
                    </TableCell>
                    <TableCell sx={{ whiteSpace: 'nowrap' }}>{row.from}</TableCell>
                    <TableCell>{row.uplift == null ? 'Not known' : row.uplift.toFixed(2)}</TableCell>
                    <TableCell>{OUTCOME[row.outcome] ?? row.outcome}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
            {price.tried.some((row) => row.several_prices) ? (
              <Note>* The case had several prices. The result is for the whole case.</Note>
            ) : null}
          </Box>
        ) : (
          <Note>No price tried here for this product in the last 12 months.</Note>
        )}
      </Box>
      <Box>
        <Heading>Suggested quantity</Heading>
        {sell.value == null ? (
          <Typography variant="body2" data-testid="suggested-quantity" sx={{ my: 0.5 }}>
            {quantity.empty_reason}
          </Typography>
        ) : (
          <>
            <Stack direction="row" spacing={3} flexWrap="wrap" useFlexGap data-testid="suggested-quantity">
              <Box>
                <Typography variant="body2">Expected to sell</Typography>
                <Main testId="expected-units" value={fmtInt(sell.value)} range={rangeText(sell.low, sell.high)} />
              </Box>
              <Box>
                <Typography variant="body2">Stock to add</Typography>
                {add.value == null ? (
                  <Typography variant="body2" color="text.secondary" data-testid="stock-to-add" sx={{ my: 0.5 }}>
                    {quantity.stock_empty_reason}
                  </Typography>
                ) : (
                  <Main testId="stock-to-add" value={fmtInt(add.value)} range={rangeText(add.low, add.high)} />
                )}
              </Box>
            </Stack>
            <Note>{chosen}</Note>
            <KeyValueList
              items={[
                { k: 'At the normal rate', v: `${fmtInt(quantity.run_rate_only_units)} units` },
                {
                  k: 'Run rate',
                  v: `${rate.weekly?.toFixed(1)} a week over ${rate.weeks_used} weeks${leftOut.length ? ` (left out: ${leftOut.join(', ')})` : ''}`,
                },
                {
                  k: 'Uplift',
                  v: uplift.reason
                    ? `× 1.00. ${uplift.reason}`
                    : `× ${uplift.value.toFixed(2)} from ${uplift.results} past results`,
                },
                ...(quantity.stock_at_start == null
                  ? []
                  : [
                      { k: 'Stock at the start', v: `about ${fmtInt(quantity.stock_at_start)}` },
                      {
                        k: 'Stock wanted after',
                        v: `${fmtInt(quantity.target_stock)} (${quantity.target_cover_weeks} weeks${quantity.target_cover_source === 'tenant_default' ? ', default' : ''})`,
                      },
                    ]),
                ...(quantity.net_gain_units == null
                  ? []
                  : [{ k: 'Net gain after the dip', v: `${fmtInt(quantity.net_gain_units)} units` }]),
                { k: 'Latest sales week', v: rate.as_of ?? 'Not known' },
              ]}
            />
            {uplift.steps.length ? (
              <Box component="ul" sx={{ m: 0, mt: 1, pl: 2.25 }} data-testid="uplift-steps">
                {uplift.steps.map((step) => (
                  <Typography key={step.group} component="li" variant="caption" color="text.secondary">
                    {step.label}:{' '}
                    {step.results
                      ? `× ${step.median?.toFixed(2)}, ${step.results} result${step.results === 1 ? '' : 's'} from ${step.cases} case${step.cases === 1 ? '' : 's'}${step.most_effect ? ' (counted most)' : ''}`
                      : 'none'}
                  </Typography>
                ))}
              </Box>
            ) : null}
          </>
        )}
        <Note>Deliveries before the start are not counted yet.</Note>
      </Box>
      {intel.flags.length ? (
        <Box data-testid="suggestion-flags">
          <Heading>Check before you save</Heading>
          <Box component="ul" sx={{ m: 0, mt: 0.5, pl: 2.25 }}>
            {intel.flags.map((flag) => (
              <Typography
                key={flag.key}
                component="li"
                variant="body2"
                color={flag.severity === 'warning' ? 'warning.main' : 'text.secondary'}
              >
                {flag.text}
              </Typography>
            ))}
          </Box>
          <Note>These are flags. They do not stop a save.</Note>
        </Box>
      ) : null}
    </Stack>
  );
}
