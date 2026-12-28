'use client';

import type React from 'react';

import {
  Alert,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableRow,
  Typography,
} from '@mui/material';

import { StewardPendingButton } from './StewardPendingButton';
import type { StewardBulkPlanSlice, StewardBulkPreviewResponse, StewardBulkTestIds } from './stewardEngine.types';
import type { useStewardBulkSteward } from './useStewardBulkSteward';

type BulkSteward = ReturnType<typeof useStewardBulkSteward>;

export function StewardBulkSection({
  bulk,
  plan,
  testIds,
  formatProposedLabel,
  formatAliasEvidence,
  showApplyAllDialog = true,
  title = 'Bulk steward preview',
  applyLabel = 'Apply',
  applyDisabled = false,
  onPreviewClose,
  previewMaxWidth = 'lg',
  renderPreview,
}: {
  bulk: BulkSteward;
  plan: StewardBulkPlanSlice;
  testIds: StewardBulkTestIds;
  formatProposedLabel: (row: Record<string, unknown>) => string;
  formatAliasEvidence: (row: Record<string, unknown>) => string | React.ReactNode;
  /** Shipment keeps apply-all in the plan toolbar — suppress duplicate dialog. */
  showApplyAllDialog?: boolean;
  title?: string;
  applyLabel?: string;
  applyDisabled?: boolean;
  /** Closed without applying. */
  onPreviewClose?: () => void;
  previewMaxWidth?: 'sm' | 'md' | 'lg';
  /** In place of the standard table, for an importer that has more to show before a confirm. */
  renderPreview?: (preview: StewardBulkPreviewResponse) => React.ReactNode;
}) {
  const {
    bulkAction,
    setBulkAction,
    bulkNotes,
    setBulkNotes,
    bulkCustomerId,
    setBulkCustomerId,
    bulkDistributorId,
    setBulkDistributorId,
    bulkProductId,
    setBulkProductId,
    bulkRawToken,
    setBulkRawToken,
    bulkConfirmIneligible,
    setBulkConfirmIneligible,
    bulkAuditNote,
    setBulkAuditNote,
    bulkRegionId,
    setBulkRegionId,
    bulkChannelId,
    setBulkChannelId,
    bulkPreferredDistributorId,
    setBulkPreferredDistributorId,
    bulkPartnerTier,
    setBulkPartnerTier,
    bulkProvisionalNotes,
    setBulkProvisionalNotes,
    bulkDistSuspiciousOk,
    setBulkDistSuspiciousOk,
    bulkProvisionalDistCode,
    setBulkProvisionalDistCode,
    bulkApplySummary,
    setBulkApplySummary,
    previewOpen,
    setPreviewOpen,
    previewData,
    bulkPreview,
    bulkApply,
    bulkFormReady,
    applyReady,
  } = bulk;

  const {
    applyAllConfirmOpen,
    setApplyAllConfirmOpen,
    applyResolutionPlan,
    readyPlanCandidateIds,
    applyAllProvisionalStats = { provisionalCustomerReady: 0, unassignedGeoReady: 0, fallbackGeoReady: 0 },
  } = plan;

  const closePreview = () => {
    setPreviewOpen(false);
    onPreviewClose?.();
  };

  return (
    <>
      {bulkApplySummary ? (
                <Alert severity="success" data-testid={testIds.applySummary} onClose={() => setBulkApplySummary(null)}>
                  {bulkApplySummary}
                </Alert>
              ) : null}

      <Dialog open={previewOpen} onClose={closePreview} fullWidth maxWidth={previewMaxWidth}>
              <DialogTitle>{title}</DialogTitle>
              <DialogContent>
                {previewData && renderPreview ? renderPreview(previewData) : previewData ? (
                  <Stack spacing={2} sx={{ mt: 1 }}>
                    <Typography variant="body2">
                      Action <strong>{previewData.action}</strong> · ok count{' '}
                      <strong>{String(previewData.totals?.ok_count ?? '—')}</strong> · staging rows (ok){' '}
                      <strong>{String(previewData.totals?.staging_rows_affected ?? '—')}</strong>
                    </Typography>
                    <Table size="small" data-testid={testIds.previewTable}>
                      <TableHead>
                        <TableRow>
                          <TableCell>ID</TableCell>
                          <TableCell>Type</TableCell>
                          <TableCell>Ok</TableCell>
                          <TableCell>Proposed name</TableCell>
                          <TableCell>Alias / evidence</TableCell>
                          <TableCell>Detail</TableCell>
                          <TableCell align="right">Rows</TableCell>
                          <TableCell align="right">Units</TableCell>
                          <TableCell align="right">Value</TableCell>
                        </TableRow>
                      </TableHead>
                      <TableBody>
                        {previewData.results.map((r) => (
                          <TableRow key={String(r.candidate_id)}>
                            <TableCell>{String(r.candidate_id)}</TableCell>
                            <TableCell>{String(r.entity_type ?? '')}</TableCell>
                            <TableCell>{String(r.ok)}</TableCell>
                            <TableCell>{formatProposedLabel(r)}</TableCell>
                            <TableCell sx={{ maxWidth: 280 }}>{formatAliasEvidence(r)}</TableCell>
                            <TableCell sx={{ maxWidth: 220 }}>
                              {String(r.detail ?? r.skip_reason ?? '')}
                              {r.idempotent_noop ? ' (already done)' : ''}
                            </TableCell>
                            <TableCell align="right">{String(r.row_count ?? '')}</TableCell>
                            <TableCell align="right">{String(r.total_units ?? '')}</TableCell>
                            <TableCell align="right">{String(r.total_reported_value ?? '')}</TableCell>
                          </TableRow>
                        ))}
                      </TableBody>
                    </Table>
                  </Stack>
                ) : null}
              </DialogContent>
              <DialogActions>
                <Button onClick={closePreview}>Close</Button>
                <StewardPendingButton
                  variant="contained"
                  pending={bulkApply.isPending}
                  pendingLabel="Applying…"
                  disabled={!applyReady || !bulkFormReady || applyDisabled}
                  onClick={bulk.confirmApply}
                >
                  {applyLabel}
                </StewardPendingButton>
              </DialogActions>
            </Dialog>

            {showApplyAllDialog ? (
            <Dialog open={applyAllConfirmOpen} onClose={() => setApplyAllConfirmOpen(false)}>
              <DialogTitle>Apply all ready rows?</DialogTitle>
              <DialogContent>
                <Typography variant="body2" sx={{ mb: 1 }}>
                  You are about to apply <strong>{readyPlanCandidateIds.length}</strong> ready candidate(s), including{' '}
                  <strong>{applyAllProvisionalStats.provisionalCustomerReady}</strong> provisional customer create(s).
                </Typography>
                {applyAllProvisionalStats.unassignedGeoReady > 0 ? (
                  <Alert severity="warning" sx={{ mb: 1 }}>
                    {applyAllProvisionalStats.unassignedGeoReady} ready provisional row(s) still have unassigned region and/or
                    channel on the plan — confirm that is intentional.
                  </Alert>
                ) : null}
                {applyAllProvisionalStats.fallbackGeoReady > 0 ? (
                  <Alert severity="info" variant="outlined" sx={{ mb: 1 }}>
                    {applyAllProvisionalStats.fallbackGeoReady} provisional row(s) use global fallback region/channel for at least
                    one dimension — source evidence did not fully resolve.
                  </Alert>
                ) : null}
                <Typography variant="caption" color="text.secondary">
                  Apply runs the same steward executors as the Mapping queue. Refresh suggestions after apply if you need an
                  updated grid.
                </Typography>
              </DialogContent>
              <DialogActions>
                <Button onClick={() => setApplyAllConfirmOpen(false)}>Cancel</Button>
                <StewardPendingButton
                  variant="contained"
                  pending={applyResolutionPlan.isPending}
                  pendingLabel="Applying…"
                  onClick={() => {
                    setApplyAllConfirmOpen(false);
                    void applyResolutionPlan.mutateAsync(readyPlanCandidateIds).catch(() => {});
                  }}
                  data-testid={testIds.applyAllConfirm}
                >
                  Apply all ready
                </StewardPendingButton>
              </DialogActions>
            </Dialog>
            ) : null}
    </>
  );
}
