'use client';

import { useState, type ReactNode } from 'react';
import {
  Alert,
  Button,
  FormControl,
  InputLabel,
  ListSubheader,
  MenuItem,
  Select,
  Stack,
  TextField,
  Typography,
} from '@mui/material';

import { safeDisplayError } from '@/lib/api';

import { StewardPendingButton } from './StewardPendingButton';
import type { StewardBulkTestIds, StewardCatalogOpt } from './stewardEngine.types';
import type { useStewardBulkSteward } from './useStewardBulkSteward';

type BulkSteward = ReturnType<typeof useStewardBulkSteward>;

const ACTION_GROUPS: Array<{ title: string; items: Array<{ value: string; label: string; onlyWhenNamed?: boolean }> }> = [
  {
    title: 'Map to existing master (one shared target)',
    items: [
      { value: 'map_customer', label: 'Map to existing customer' },
      { value: 'map_distributor', label: 'Map to existing distributor' },
      { value: 'resolve_product', label: 'Resolve product (ProductAlias)' },
      { value: 'map_case', label: 'Map to existing case', onlyWhenNamed: true },
    ],
  },
  {
    title: 'Create provisional masters (one per selected candidate)',
    items: [
      { value: 'create_provisional_customer', label: 'Create provisional customers' },
      { value: 'create_provisional_distributor', label: 'Create provisional distributors' },
    ],
  },
  {
    title: 'Plan (resolution suggestions only)',
    items: [
      { value: 'apply_suggested_region', label: 'Apply suggested region to plan' },
      { value: 'set_plan_fallback_channel', label: 'Set job fallback channel' },
    ],
  },
  {
    title: 'Other',
    items: [
      { value: 'create_case', label: 'New case when the payments are applied', onlyWhenNamed: true },
      { value: 'ignore', label: 'Ignore candidate' },
      { value: 'restore', label: 'Bring back', onlyWhenNamed: true },
    ],
  },
];

export function StewardBulkActionInlineForm({
  bulk,
  regions,
  channels,
  onCancel,
  testIds,
  renderMapCustomerFields,
  actions,
  actionLabels,
  actionFieldLabel = 'Bulk action',
  renderTargetField,
  renderPreferredDistributorField,
  allowRawToken = true,
  extraFields,
  title = 'Bulk steward',
  hint,
  previewLabel = 'Preview bulk steward',
  previewDisabled = false,
  applyInPreviewOnly = false,
}: {
  bulk: BulkSteward;
  regions: StewardCatalogOpt[];
  channels: StewardCatalogOpt[];
  onCancel: () => void;
  testIds: StewardBulkTestIds;
  renderMapCustomerFields?: (args: {
    searchQuery: string;
    onSearchQueryChange: (q: string) => void;
    customerId: number | '';
    onCustomerIdChange: (id: number | '') => void;
    searchTestId: string;
    selectTestId: string;
  }) => ReactNode;
  /** The actions this importer has here. Left out, all of them. */
  actions?: readonly string[];
  /** Other words for an action, where this importer does something else with it. */
  actionLabels?: Record<string, string>;
  actionFieldLabel?: string;
  /** A search in place of the id field, for a map to one existing record. */
  renderTargetField?: (action: string) => ReactNode;
  renderPreferredDistributorField?: () => ReactNode;
  allowRawToken?: boolean;
  /** More fields for the chosen action. */
  extraFields?: ReactNode;
  title?: string;
  hint?: ReactNode;
  previewLabel?: string;
  previewDisabled?: boolean;
  /** Confirm in the preview dialog only, not with a second button here. */
  applyInPreviewOnly?: boolean;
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
    bulkPreview,
    bulkApply,
    bulkFormReady,
    applyReady,
  } = bulk;

  const [bulkCustQ, setBulkCustQ] = useState('');
  const groups = ACTION_GROUPS.map((g) => ({
    ...g,
    items: g.items.filter((i) => (actions ? actions.includes(i.value) : !i.onlyWhenNamed)),
  })).filter((g) => g.items.length > 0);

  return (
    <Stack
      spacing={2}
      data-testid={testIds.actionForm}
      sx={{
        p: 2,
        border: 1,
        borderColor: 'divider',
        borderRadius: 1,
        bgcolor: 'action.hover',
      }}
    >
      <Stack direction="row" alignItems="center" justifyContent="space-between" flexWrap="wrap" useFlexGap>
        <Typography variant="subtitle2">{title}</Typography>
        <Button size="small" onClick={onCancel} data-testid={testIds.formCancel}>
          Cancel
        </Button>
      </Stack>
      {allowRawToken ? (
        <Typography variant="caption" color="text.secondary">
          Bulk raw-token override applies only to <strong>map / resolve product</strong>; provisional creates always use
          each candidate&apos;s own samples for aliases.
        </Typography>
      ) : null}
      {hint}
      <FormControl size="small" fullWidth>
        <InputLabel id={testIds.actionSelectLabelId}>{actionFieldLabel}</InputLabel>
        <Select
          labelId={testIds.actionSelectLabelId}
          label={actionFieldLabel}
          value={bulkAction}
          onChange={(e) => setBulkAction(e.target.value)}
        >
          {groups.flatMap((g) => [
            <ListSubheader key={g.title} disableSticky>{g.title}</ListSubheader>,
            ...g.items.map((i) => (
              <MenuItem key={i.value} value={i.value}>{actionLabels?.[i.value] ?? i.label}</MenuItem>
            )),
          ])}
        </Select>
      </FormControl>
      {bulkAction === 'ignore' ? (
        <TextField
          label="Notes (optional)"
          value={bulkNotes}
          onChange={(e) => setBulkNotes(e.target.value)}
          fullWidth
          size="small"
        />
      ) : null}
      {renderTargetField?.(bulkAction)}
      {bulkAction === 'map_customer' && !renderTargetField
        ? renderMapCustomerFields?.({
            searchQuery: bulkCustQ,
            onSearchQueryChange: setBulkCustQ,
            customerId: bulkCustomerId === '' ? '' : Number(bulkCustomerId),
            onCustomerIdChange: (id) => setBulkCustomerId(id === '' ? '' : String(id)),
            searchTestId: testIds.customerSearch,
            selectTestId: testIds.customerSelect,
          })
        : null}
      {bulkAction === 'map_distributor' && !renderTargetField ? (
        <TextField
          label="Distributor id"
          value={bulkDistributorId}
          onChange={(e) => setBulkDistributorId(e.target.value)}
          type="number"
          required
          fullWidth
          size="small"
        />
      ) : null}
      {bulkAction === 'resolve_product' && !renderTargetField ? (
        <Stack spacing={1}>
          <TextField
            label="Product id"
            value={bulkProductId}
            onChange={(e) => setBulkProductId(e.target.value)}
            type="number"
            required
            fullWidth
            size="small"
          />
          <label>
            <input
              type="checkbox"
              checked={bulkConfirmIneligible}
              onChange={(e) => setBulkConfirmIneligible(e.target.checked)}
            />{' '}
            Confirm inactive/ineligible product (requires audit note)
          </label>
          <TextField
            label="Audit note (when confirming inactive)"
            value={bulkAuditNote}
            onChange={(e) => setBulkAuditNote(e.target.value)}
            fullWidth
            size="small"
            multiline
            minRows={2}
          />
        </Stack>
      ) : null}
      {bulkAction === 'apply_suggested_region' ? (
        <Alert severity="info" variant="outlined">
          Copies each selected customer&apos;s <strong>region_evidence.suggested_region_id</strong> into plan overrides
          (plan-only until Apply ready). Use the Customers tab country fallback for job-level defaults when province is
          empty.
        </Alert>
      ) : null}
      {bulkAction === 'set_plan_fallback_channel' ? (
        <Stack spacing={1}>
          <Alert severity="info" variant="outlined">
            Sets a <strong>job-level</strong> fallback channel for resolution suggestions when the file does not supply a
            resolvable channel. Does not change uploaded rows.
          </Alert>
          <FormControl size="small" fullWidth>
            <InputLabel id={testIds.planChannelLabelId}>Fallback channel</InputLabel>
            <Select
              labelId={testIds.planChannelLabelId}
              label="Fallback channel"
              value={bulkChannelId}
              onChange={(e) => setBulkChannelId(String(e.target.value))}
            >
              <MenuItem value="">
                <em>None</em>
              </MenuItem>
              {channels.map((c) => (
                <MenuItem key={c.id} value={String(c.id)}>
                  {c.code} — {c.name}
                </MenuItem>
              ))}
            </Select>
          </FormControl>
        </Stack>
      ) : null}
      {bulkAction === 'create_provisional_customer' ? (
        <Stack spacing={1}>
          <Alert severity="info" variant="outlined" data-testid={testIds.provCustomerHint}>
            One new <strong>unverified</strong> customer account per selected row; display names follow dealer/source
            evidence.
          </Alert>
          <FormControl size="small" fullWidth>
            <InputLabel id={testIds.regionLabelId}>Fallback region (optional)</InputLabel>
            <Select
              labelId={testIds.regionLabelId}
              label="Fallback region (optional)"
              value={bulkRegionId}
              onChange={(e) => setBulkRegionId(String(e.target.value))}
            >
              <MenuItem value="">
                <em>None — use source + catalog resolution only</em>
              </MenuItem>
              {regions.map((r) => (
                <MenuItem key={r.id} value={String(r.id)}>
                  {r.code} — {r.name}
                </MenuItem>
              ))}
            </Select>
          </FormControl>
          <FormControl size="small" fullWidth>
            <InputLabel id={testIds.channelLabelId}>Fallback channel (optional)</InputLabel>
            <Select
              labelId={testIds.channelLabelId}
              label="Fallback channel (optional)"
              value={bulkChannelId}
              onChange={(e) => setBulkChannelId(String(e.target.value))}
            >
              <MenuItem value="">
                <em>None — use source + catalog resolution only</em>
              </MenuItem>
              {channels.map((c) => (
                <MenuItem key={c.id} value={String(c.id)}>
                  {c.code} — {c.name}
                </MenuItem>
              ))}
            </Select>
          </FormControl>
          <FormControl size="small" fullWidth>
            <InputLabel id={testIds.tierLabelId}>Partner tier</InputLabel>
            <Select
              labelId={testIds.tierLabelId}
              label="Partner tier"
              value={bulkPartnerTier}
              onChange={(e) => setBulkPartnerTier(e.target.value)}
            >
              <MenuItem value="unmanaged">unmanaged</MenuItem>
              <MenuItem value="strategic">strategic</MenuItem>
              <MenuItem value="tier_1">tier_1</MenuItem>
              <MenuItem value="tier_2">tier_2</MenuItem>
              <MenuItem value="tier_3">tier_3</MenuItem>
              <MenuItem value="core">core</MenuItem>
              <MenuItem value="long_tail">long_tail</MenuItem>
            </Select>
          </FormControl>
          {renderPreferredDistributorField ? renderPreferredDistributorField() : (
            <TextField
              label="Preferred distributor id (optional)"
              value={bulkPreferredDistributorId}
              onChange={(e) => setBulkPreferredDistributorId(e.target.value)}
              type="number"
              fullWidth
              size="small"
            />
          )}
          <TextField
            label="Notes appended to each new customer (optional)"
            value={bulkProvisionalNotes}
            onChange={(e) => setBulkProvisionalNotes(e.target.value)}
            fullWidth
            size="small"
            multiline
            minRows={2}
          />
        </Stack>
      ) : null}
      {bulkAction === 'create_provisional_distributor' ? (
        <Stack spacing={1}>
          <Alert severity="info" variant="outlined" data-testid={testIds.provDistHint}>
            One provisional distributor per selected row; names come from token samples.
          </Alert>
          <TextField
            label="Distributor code override (optional)"
            value={bulkProvisionalDistCode}
            onChange={(e) => setBulkProvisionalDistCode(e.target.value)}
            fullWidth
            size="small"
          />
          <label>
            <input
              type="checkbox"
              checked={bulkDistSuspiciousOk}
              onChange={(e) => setBulkDistSuspiciousOk(e.target.checked)}
              data-testid={testIds.distSuspicious}
            />{' '}
            Confirm create despite placeholder-like tokens
          </label>
        </Stack>
      ) : null}
      {allowRawToken && (bulkAction === 'map_customer' || bulkAction === 'map_distributor' || bulkAction === 'resolve_product') ? (
        <TextField
          label="Raw token override for all selected (optional)"
          value={bulkRawToken}
          onChange={(e) => setBulkRawToken(e.target.value)}
          fullWidth
          size="small"
        />
      ) : null}
      {extraFields}
      <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap>
        <StewardPendingButton
          variant="outlined"
          pending={bulkPreview.isPending}
          pendingLabel="Previewing…"
          disabled={!bulkFormReady || bulkApply.isPending || previewDisabled}
          onClick={() => void bulkPreview.mutateAsync().catch(() => {})}
          data-testid={testIds.previewInline}
        >
          {previewLabel}
        </StewardPendingButton>
        {applyInPreviewOnly ? null : <StewardPendingButton
          variant="contained"
          pending={bulkApply.isPending}
          pendingLabel="Applying…"
          disabled={!applyReady || !bulkFormReady || bulkPreview.isPending}
          onClick={bulk.confirmApply}
          data-testid={testIds.apply}
        >
          Apply bulk steward
        </StewardPendingButton>}
      </Stack>
      {bulkPreview.isError ? (
        <Alert severity="error" data-testid={testIds.previewError}>
          {safeDisplayError(bulkPreview.error)}
        </Alert>
      ) : null}
      {bulkApply.isError ? (
        <Alert severity="error" data-testid={testIds.applyError}>
          {safeDisplayError(bulkApply.error)}
        </Alert>
      ) : null}
    </Stack>
  );
}
