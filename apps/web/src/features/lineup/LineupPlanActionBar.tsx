'use client';

import { Box, Button, Stack, Typography } from '@mui/material';
import { alpha, useTheme } from '@mui/material/styles';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';

import { LineupValuesDialog } from '@/features/lineup/LineupValuesDialog';
import { nextLineupQuarter } from '@/features/lineup/lineupQuarter';
import { formatUnits, type ApplyNetRequirementResponse } from '@/features/lineup/lineupTypes';
import type { LineupSlice } from '@/features/lineup/lineupViews';
import { useLineupNetRequirement } from '@/features/lineup/useLineupNetRequirement';
import { apiDownloadBlob, apiPost } from '@/lib/api';

type Props = {
  slice?: LineupSlice | null;
  /** Start date of the newest quarter in the list. */
  newestShown?: string;
};

export function LineupPlanActionBar({ slice = null, newestShown }: Props) {
  const theme = useTheme();
  const qc = useQueryClient();
  const [applyMsg, setApplyMsg] = useState<string | null>(null);
  const [exporting, setExporting] = useState(false);
  const [valuesOpen, setValuesOpen] = useState(false);
  const { periodStart: applyPeriodStart, periodLabel: applyPeriodLabel } = nextLineupQuarter();
  const applyBias = true;

  const { data: netReq, refetch: refetchNetReq, isFetching } = useLineupNetRequirement(applyBias);

  const netTotal = Math.round((netReq?.rows ?? []).reduce((s, r) => s + (r.net_requirement || 0), 0));

  const applyNetReq = useMutation({
    mutationFn: () =>
      apiPost<ApplyNetRequirementResponse>('/api/v1/lineup/apply-net-requirement', {
        confirm: true,
        period_start: applyPeriodStart,
        period_label: applyPeriodLabel.trim() || null,
        replace_matching: true,
        limit: 200,
        horizon_weeks: 13,
        apply_bias: applyBias,
        write_commercial_case: true,
      }),
    onSuccess: (res) => {
      setApplyMsg(`Applied: inserted ${res.inserted}, updated ${res.updated}`);
      void qc.invalidateQueries({ queryKey: ['lineup-items'] });
    },
    onError: (err) => setApplyMsg(err instanceof Error ? err.message : String(err)),
  });

  return (
    <Box
      data-testid="lineup-plan-action-bar"
      sx={{
        display: 'flex',
        alignItems: 'center',
        gap: 2,
        px: 2.75,
        py: 1.25,
        borderTop: `1px solid ${theme.palette.divider}`,
        bgcolor: 'background.paper',
        flexWrap: 'wrap',
      }}
    >
      <Typography
        sx={{ fontFamily: '"IBM Plex Mono", monospace', fontSize: '9.5px', letterSpacing: '0.08em', textTransform: 'uppercase', color: alpha(theme.palette.text.primary, 0.45) }}
      >
        Net requirement
      </Typography>
      <Typography sx={{ fontFamily: '"IBM Plex Mono", monospace', fontSize: '12px', color: alpha(theme.palette.text.primary, 0.75) }}>
        {formatUnits(netTotal)} units to buy
      </Typography>
      <Typography data-testid="lineup-next-quarter" sx={{ fontSize: '12px', color: 'text.primary' }}>
        Next quarter {applyPeriodLabel}
      </Typography>
      {applyMsg ? (
        <Typography sx={{ fontSize: '11px', color: alpha(theme.palette.text.primary, 0.6) }}>{applyMsg}</Typography>
      ) : null}
      <Stack direction="row" spacing={1} sx={{ ml: 'auto' }} flexWrap="wrap" useFlexGap>
        <Button
          size="small"
          data-testid="lineup-values"
          onClick={() => setValuesOpen(true)}
          sx={{ textTransform: 'none', borderColor: 'divider', color: 'text.secondary' }}
          variant="outlined"
        >
          Costs and reserves
        </Button>
        <Button
          size="small"
          data-testid="lineup-net-calc"
          disabled={isFetching}
          onClick={() => void refetchNetReq()}
          sx={{ textTransform: 'none', borderColor: 'divider', color: 'text.secondary' }}
          variant="outlined"
        >
          Calc
        </Button>
        <Button
          size="small"
          component="a"
          href="/admin/imports?unified=1"
          data-testid="lineup-unified-import"
          sx={{ textTransform: 'none', borderColor: 'divider', color: 'text.secondary' }}
          variant="outlined"
        >
          Import a lineup file
        </Button>
        <Button
          size="small"
          component="a"
          href="/lineup/new-customer"
          data-testid="lineup-new-customer-link"
          sx={{ textTransform: 'none', borderColor: 'divider', color: 'text.secondary' }}
          variant="outlined"
        >
          New customer line-up
        </Button>
        <Button
          size="small"
          data-testid="lineup-net-export"
          disabled={exporting}
          onClick={() => {
            const q = new URLSearchParams({
              limit: '200',
              apply_bias: 'true',
              period_start: applyPeriodStart,
              period_label: applyPeriodLabel,
            });
            setExporting(true);
            setApplyMsg(null);
            void apiDownloadBlob(
              `/api/v1/lineup/net-requirement/export.xlsx?${q.toString()}`,
              'lineup_net_requirement.xlsx',
            )
              .then(() => setApplyMsg(`Exported tenant workbook for ${applyPeriodLabel}`))
              .catch((err: unknown) => setApplyMsg(err instanceof Error ? err.message : String(err)))
              .finally(() => setExporting(false));
          }}
          sx={{ textTransform: 'none', borderColor: 'divider', color: 'text.secondary' }}
          variant="outlined"
        >
          {exporting ? 'Exporting…' : 'Export'}
        </Button>
        <Button
          size="small"
          variant="contained"
          data-testid="lineup-apply-net-requirement"
          disabled={applyNetReq.isPending || !(netReq?.rows?.length)}
          onClick={() => {
            if (!window.confirm(`Apply net requirement into draft lineup for ${applyPeriodLabel}?`)) return;
            setApplyMsg(null);
            void applyNetReq.mutate();
          }}
        >
          {applyNetReq.isPending ? 'Applying…' : 'Apply'}
        </Button>
      </Stack>
      {valuesOpen ? (
        <LineupValuesDialog
          periodStart={slice?.periodStart ?? newestShown}
          customerId={slice?.customerId}
          onClose={() => setValuesOpen(false)}
        />
      ) : null}
    </Box>
  );
}
