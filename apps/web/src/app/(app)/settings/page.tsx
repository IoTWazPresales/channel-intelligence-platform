'use client';

import {
  Alert,
  Box,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Divider,
  FormControl,
  FormHelperText,
  InputLabel,
  MenuItem,
  Paper,
  Select,
  Stack,
  TextField,
  Typography,
} from '@mui/material';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useMemo, useState } from 'react';

import { AdminChrome } from '@/features/administration/AdminChrome';
import { BusinessCalendarPanel } from '@/features/settings/BusinessCalendarPanel';
import { LocaleSettingsFields, recordToVatRows, vatRowsToRecord, type VatCountryRow } from '@/features/settings/LocaleSettingsFields';
import type { CountryOption } from '@/features/settings/localeCatalog';
import { TENANT_PROFILE_QUERY_ROOT } from '@/features/settings/MoneyFormatBridge';
import { setMoneyFormat } from '@/features/settings/moneyFormat';
import { MapSettingsPanel } from '@/features/settings/MapSettingsPanel';
import { DashboardDefaultsPanel } from '@/features/settings/DashboardDefaultsPanel';
import { ComparabilitySettingsPanel } from '@/features/settings/ComparabilitySettingsPanel';
import { DiscoverySettingsPanel } from '@/features/settings/DiscoverySettingsPanel';
import { SemanticCatalogOverlayPanel } from '@/features/settings/SemanticCatalogOverlayPanel';
import { ShippingDigestRecipientsPanel } from '@/features/shipping-mailer';
import { UsedPromotionTypes } from '@/features/promotions-funding/UsedPromotionTypes';
import { useCurrentUser } from '@/features/shell/useCurrentUser';
import { LINE_IDENTIFIER_PREFERENCES, type LineIdentifierPreference } from '@/features/tenant/lineIdentifier';
import { apiGet, apiPost, apiPut, getApiBase, safeDisplayError } from '@/lib/api';
import { loadWipeAvailability } from '@/lib/wipeAvailability';
import { useUiStore } from '@/stores/uiStore';

const WIPE_CONFIRM_PHRASE = 'DELETE ALL APPLICATION DATA';

type ConstraintAxis = 'money' | 'support_pct' | 'dual' | 'none';
type OverBudgetAction = 'require_reapproval' | 'warn' | 'block';
type ReservationSource = 'derived_from_profit' | 'explicit_column' | 'hybrid';
type PmAttributionMode = 'business_line' | 'person_field' | 'none';

type LineupExportColumn = { field: string; header: string };

type ReportingCadence =
  | 'weekly_monday'
  | 'weekly_tuesday'
  | 'weekly_wednesday'
  | 'weekly_thursday'
  | 'weekly_friday'
  | 'weekly_saturday'
  | 'weekly_sunday'
  | 'daily';

type ClaimBack = 'off' | 'on';

type TenantCommercialProfile = {
  tenant_id: string;
  constraint_axis: ConstraintAxis;
  over_budget_action: OverBudgetAction;
  reservation_source: ReservationSource;
  pm_attribution_mode: PmAttributionMode;
  line_identifier_preference?: LineIdentifierPreference;
  reporting_cadence?: ReportingCadence;
  woc_min_velocity_days?: number;
  lineup_export_sheets?: { net_requirement: string; draft_lineup: string };
  lineup_export_columns?: LineupExportColumn[];
  overrides_present: string[];
  claim_back_negative_support?: ClaimBack;
  vat_rate_pct?: number | null;
  below_srp_tolerance?: number | null;
  planner_margin_floor_pct?: number | null;
  vat_rate_not_configured?: boolean;
  vat_rate_by_country?: Record<string, number>;
  currency_code?: string | null;
  reporting_timezone?: string | null;
  formatting_locale?: string | null;
  monitored_currency_codes?: string[];
  monitored_timezones?: string[];
  profit_reservation_margins?: ProfitReservationMargins | null;
  cpor_promotion_types?: string[];
  cpor_channels?: string[];
  cpor_stock_promote_type?: string | null;
  hard_enforce_budget: boolean;
  money_ceiling_usd: number | null;
  support_norms_trailing_quarters: number;
};

type ProfitReservationMargins = {
  customer_margin_pct: number;
  customer_rebate_pct: number;
  distributor_margin_pct: number;
};

const MARGIN_FIELDS: { key: keyof ProfitReservationMargins; label: string; testId: string }[] = [
  { key: 'customer_margin_pct', label: 'Customer margin', testId: 'tenant-profile-customer-margin' },
  { key: 'customer_rebate_pct', label: 'Customer rebate', testId: 'tenant-profile-customer-rebate' },
  { key: 'distributor_margin_pct', label: 'Distributor margin', testId: 'tenant-profile-distributor-margin' },
];

const EMPTY_MARGINS: Record<keyof ProfitReservationMargins, string> = {
  customer_margin_pct: '',
  customer_rebate_pct: '',
  distributor_margin_pct: '',
};

const CONSTRAINT_AXIS_OPTIONS: ConstraintAxis[] = ['money', 'support_pct', 'dual', 'none'];
const OVER_BUDGET_ACTION_OPTIONS: OverBudgetAction[] = ['require_reapproval', 'warn', 'block'];
const RESERVATION_SOURCE_OPTIONS: ReservationSource[] = ['derived_from_profit', 'explicit_column', 'hybrid'];
const PM_ATTRIBUTION_MODE_OPTIONS: PmAttributionMode[] = ['business_line', 'person_field', 'none'];
const LINE_IDENTIFIER_OPTIONS: readonly LineIdentifierPreference[] = LINE_IDENTIFIER_PREFERENCES;
const LINE_IDENTIFIER_LABELS: Record<LineIdentifierPreference, string> = {
  sku: 'SKU',
  sales_model: 'Sales model number',
  both: 'SKU and sales model number (two columns)',
};
const REPORTING_CADENCE_OPTIONS: ReportingCadence[] = [
  'weekly_monday',
  'weekly_tuesday',
  'weekly_wednesday',
  'weekly_thursday',
  'weekly_friday',
  'weekly_saturday',
  'weekly_sunday',
  'daily',
];

export default function SettingsPage() {
  const apiDisplay =
    getApiBase() ||
    'Same-origin /api/. (rewritten to FastAPI in next dev when NEXT_PUBLIC_API_URL is unset)';
  const density = useUiStore((s) => s.density);
  const colorMode = useUiStore((s) => s.colorMode);
  const qc = useQueryClient();
  const [wipeOpen, setWipeOpen] = useState(false);
  const [wipePhrase, setWipePhrase] = useState('');

  const { data: me } = useCurrentUser();
  const isAdmin = String(me?.role || '').toLowerCase() === 'admin';
  const canEditDiscovery = isAdmin || me?.role === 'steward';

  const tenantProfileQuery = useQuery({
    queryKey: ['auth', 'tenant-commercial-profile'],
    queryFn: () => apiGet<TenantCommercialProfile>('/api/v1/auth/tenant-commercial-profile'),
    staleTime: 30_000,
  });
  const isoCountryQuery = useQuery({
    queryKey: ['reference', 'countries'],
    queryFn: () => apiGet<{ countries: { alpha2: string; name: string }[] }>('/api/v1/reference/countries'),
    staleTime: 300_000,
  });
  const isoCountries = useMemo<CountryOption[]>(
    () =>
      (isoCountryQuery.data?.countries ?? []).map((row) => ({
        code: row.alpha2,
        name: row.name,
        label: `${row.alpha2} — ${row.name}`,
      })),
    [isoCountryQuery.data],
  );
  const isoCountriesStatus = isoCountryQuery.isError ? 'error' : isoCountryQuery.isPending ? 'loading' : 'ready';

  const [constraintAxis, setConstraintAxis] = useState<ConstraintAxis>('money');
  const [overBudgetAction, setOverBudgetAction] = useState<OverBudgetAction>('require_reapproval');
  const [reservationSource, setReservationSource] = useState<ReservationSource>('derived_from_profit');
  const [pmAttributionMode, setPmAttributionMode] = useState<PmAttributionMode>('business_line');
  const [claimBack, setClaimBack] = useState<ClaimBack>('off');
  const [lineIdentifierPreference, setLineIdentifierPreference] =
    useState<LineIdentifierPreference>('sku');
  const [reportingCadence, setReportingCadence] = useState<ReportingCadence>('weekly_monday');
  const [wocMinVelocityDays, setWocMinVelocityDays] = useState(90);
  // Opus R-05: shown only when the tenant set it; never pre-filled with a country rate.
  const [vatRatePct, setVatRatePct] = useState('');
  const [belowSrpTolerance, setBelowSrpTolerance] = useState('');
  const [marginFloor, setMarginFloor] = useState('');
  const [vatRows, setVatRows] = useState<VatCountryRow[]>([]);
  const [currencyCode, setCurrencyCode] = useState('');
  const [monitoredCurrencies, setMonitoredCurrencies] = useState<string[]>([]);
  const [reportingTimezone, setReportingTimezone] = useState('');
  const [monitoredTimezones, setMonitoredTimezones] = useState<string[]>([]);
  const [formattingLocale, setFormattingLocale] = useState('');
  const [margins, setMargins] = useState(EMPTY_MARGINS);
  const [promotionTypesText, setPromotionTypesText] = useState('');
  const [channelsText, setChannelsText] = useState('');
  const [stockPromoteType, setStockPromoteType] = useState('');
  const [exportNetReqSheet, setExportNetReqSheet] = useState('NetRequirement');
  const [exportDraftSheet, setExportDraftSheet] = useState('DraftLineup');
  const [exportColumns, setExportColumns] = useState<LineupExportColumn[]>([]);
  const [profileSaveOk, setProfileSaveOk] = useState<string | null>(null);
  const [profileSaveError, setProfileSaveError] = useState<string | null>(null);

  useEffect(() => {
    if (!tenantProfileQuery.data) return;
    setConstraintAxis(tenantProfileQuery.data.constraint_axis);
    setOverBudgetAction(tenantProfileQuery.data.over_budget_action);
    setReservationSource(tenantProfileQuery.data.reservation_source);
    setPmAttributionMode(tenantProfileQuery.data.pm_attribution_mode);
    setClaimBack(tenantProfileQuery.data.claim_back_negative_support ?? 'off');
    if (tenantProfileQuery.data.line_identifier_preference) {
      setLineIdentifierPreference(tenantProfileQuery.data.line_identifier_preference);
    }
    if (tenantProfileQuery.data.reporting_cadence) {
      setReportingCadence(tenantProfileQuery.data.reporting_cadence);
    }
    if (tenantProfileQuery.data.overrides_present?.includes('vat_rate_pct') && typeof tenantProfileQuery.data.vat_rate_pct === 'number') {
      setVatRatePct(String(tenantProfileQuery.data.vat_rate_pct));
    }
    if (
      tenantProfileQuery.data.overrides_present?.includes('below_srp_tolerance')
      && typeof tenantProfileQuery.data.below_srp_tolerance === 'number'
    ) {
      setBelowSrpTolerance(String(tenantProfileQuery.data.below_srp_tolerance));
    }
    if (typeof tenantProfileQuery.data.planner_margin_floor_pct === 'number') {
      setMarginFloor(String(tenantProfileQuery.data.planner_margin_floor_pct));
    }
    setVatRows(recordToVatRows(tenantProfileQuery.data.vat_rate_by_country));
    setCurrencyCode(tenantProfileQuery.data.currency_code ?? '');
    setMonitoredCurrencies(tenantProfileQuery.data.monitored_currency_codes ?? []);
    setReportingTimezone(tenantProfileQuery.data.reporting_timezone ?? '');
    setMonitoredTimezones(tenantProfileQuery.data.monitored_timezones ?? []);
    setFormattingLocale(tenantProfileQuery.data.formatting_locale ?? '');
    const savedMargins = tenantProfileQuery.data.profit_reservation_margins;
    setMargins(
      savedMargins
        ? {
            customer_margin_pct: String(savedMargins.customer_margin_pct),
            customer_rebate_pct: String(savedMargins.customer_rebate_pct),
            distributor_margin_pct: String(savedMargins.distributor_margin_pct),
          }
        : EMPTY_MARGINS,
    );
    setPromotionTypesText((tenantProfileQuery.data.cpor_promotion_types ?? []).join('\n'));
    setChannelsText((tenantProfileQuery.data.cpor_channels ?? []).join('\n'));
    setStockPromoteType(tenantProfileQuery.data.cpor_stock_promote_type ?? '');
    if (typeof tenantProfileQuery.data.woc_min_velocity_days === 'number') {
      setWocMinVelocityDays(tenantProfileQuery.data.woc_min_velocity_days);
    }
    const sheets = tenantProfileQuery.data.lineup_export_sheets;
    if (sheets?.net_requirement) setExportNetReqSheet(sheets.net_requirement);
    if (sheets?.draft_lineup) setExportDraftSheet(sheets.draft_lineup);
    if (tenantProfileQuery.data.lineup_export_columns?.length) {
      setExportColumns(tenantProfileQuery.data.lineup_export_columns);
    }
  }, [tenantProfileQuery.data]);

  // A cleared field that was saved before is sent as null (clears it); one never set is left out.
  const savedKeys = tenantProfileQuery.data?.overrides_present ?? [];
  const clearOrOmit = (key: string) => (savedKeys.includes(key) ? null : undefined);
  const marginValues = Object.values(margins).map((v) => v.trim());

  const tenantProfileMutation = useMutation({
    mutationFn: () =>
      apiPut<TenantCommercialProfile>('/api/v1/auth/tenant-commercial-profile', {
        constraint_axis: constraintAxis,
        over_budget_action: overBudgetAction,
        reservation_source: reservationSource,
        pm_attribution_mode: pmAttributionMode,
        line_identifier_preference: lineIdentifierPreference,
        claim_back_negative_support: claimBack,
        reporting_cadence: reportingCadence,
        woc_min_velocity_days: wocMinVelocityDays,
        vat_rate_pct: vatRatePct.trim() ? Number(vatRatePct) : undefined,
        below_srp_tolerance: belowSrpTolerance.trim()
          ? Number(belowSrpTolerance)
          : clearOrOmit('below_srp_tolerance'),
        planner_margin_floor_pct: marginFloor.trim()
          ? Number(marginFloor)
          : clearOrOmit('planner_margin_floor_pct'),
        vat_rate_by_country: vatRows.some((row) => row.country || row.rate)
          ? vatRowsToRecord(vatRows)
          : clearOrOmit('vat_rate_by_country'),
        currency_code: currencyCode.trim() ? currencyCode.trim().toUpperCase() : clearOrOmit('currency_code'),
        monitored_currency_codes: monitoredCurrencies.length
          ? monitoredCurrencies
          : clearOrOmit('monitored_currency_codes'),
        reporting_timezone: reportingTimezone.trim() || clearOrOmit('reporting_timezone'),
        monitored_timezones: monitoredTimezones.length
          ? monitoredTimezones
          : clearOrOmit('monitored_timezones'),
        formatting_locale: formattingLocale.trim() || clearOrOmit('formatting_locale'),
        profit_reservation_margins: marginValues.every(Boolean)
          ? {
              customer_margin_pct: Number(margins.customer_margin_pct),
              customer_rebate_pct: Number(margins.customer_rebate_pct),
              distributor_margin_pct: Number(margins.distributor_margin_pct),
            }
          : marginValues.some(Boolean)
            ? Object.fromEntries(Object.entries(margins).map(([k, v]) => [k, v.trim() ? Number(v) : null]))
            : clearOrOmit('profit_reservation_margins'),
        cpor_promotion_types: promotionTypesText.trim()
          ? promotionTypesText.split(/\r?\n/).map((line) => line.trim()).filter(Boolean)
          : undefined,
        cpor_channels: channelsText.trim()
          ? channelsText.split(/\r?\n/).map((line) => line.trim()).filter(Boolean)
          : undefined,
        cpor_stock_promote_type: stockPromoteType.trim() || undefined,
        lineup_export_net_requirement_sheet: exportNetReqSheet.trim() || undefined,
        lineup_export_draft_sheet: exportDraftSheet.trim() || undefined,
        lineup_export_columns: exportColumns.length ? exportColumns : undefined,
      }),
    onSuccess: async (data) => {
      setProfileSaveError(null);
      setProfileSaveOk('Saved.');
      qc.setQueryData(['auth', 'tenant-commercial-profile'], data);
      if (me?.tenant_id) qc.setQueryData([...TENANT_PROFILE_QUERY_ROOT, me.tenant_id], data);
      setMoneyFormat({
        locale: data.formatting_locale ?? null,
        primaryCurrency: data.currency_code ?? null,
      });
    },
    onError: (err) => {
      setProfileSaveOk(null);
      setProfileSaveError(safeDisplayError(err));
    },
  });

  const { data: wipeStatus, isPending: wipeStatusPending } = useQuery({
    queryKey: ['dev-database-wipe-status'],
    queryFn: ({ signal }) => loadWipeAvailability(signal),
    staleTime: 30_000,
  });

  const wipeMutation = useMutation({
    mutationFn: () => apiPost<{ ok: boolean; rows_deleted: number }>('/api/v1/dev/database-wipe', { confirm: true }),
    onSuccess: async (data) => {
      setWipeOpen(false);
      setWipePhrase('');
      await qc.invalidateQueries();
      window.alert(`Database wiped. ${data.rows_deleted} row(s) deleted. Reload the page if grids look stale.`);
    },
  });

  // These panels do not use the tenant profile form. Kept as one element, they are not drawn again on every
  // keystroke in that form.
  const otherPanels = useMemo(
    () => (
      <>
        <Divider sx={{ my: 3 }} />
        <MapSettingsPanel />
        {canEditDiscovery ? (
          <>
            <Divider sx={{ my: 3 }} />
            <DiscoverySettingsPanel />
            <Divider sx={{ my: 3 }} />
            <ComparabilitySettingsPanel />
            <Divider sx={{ my: 3 }} />
            <DashboardDefaultsPanel />
          </>
        ) : null}

        {isAdmin ? (
          <>
            <Divider sx={{ my: 3 }} />
            <BusinessCalendarPanel canEdit={isAdmin} />
            <Divider sx={{ my: 3 }} />
            <ShippingDigestRecipientsPanel />
            <Divider sx={{ my: 3 }} />
            <SemanticCatalogOverlayPanel />
          </>
        ) : null}
      </>
    ),
    [canEditDiscovery, isAdmin],
  );

  const phraseOk = useMemo(() => wipePhrase.trim() === WIPE_CONFIRM_PHRASE, [wipePhrase]);

  return (
    <AdminChrome>
      <Alert severity="info" sx={{ mb: 2 }}>
        Authentication and per-user preferences are not fully wired yet. Density is saved in the browser; API
        location is build-time for the web bundle.
      </Alert>
      <Paper sx={{ p: 3 }}>
        <Typography variant="subtitle1" fontWeight={600} gutterBottom>
          API base URL
        </Typography>
        <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>
          <code style={{ wordBreak: 'break-all' }}>{apiDisplay}</code>
        </Typography>
        <Typography variant="caption" color="text.disabled">
          Set <code>NEXT_PUBLIC_API_URL</code> before <code>pnpm build</code> or in Docker build args to pin the API
          host. Leave it unset in <code>next dev</code> to use same-origin <code>/api/v1/.</code> (proxied by{' '}
          <code>src/app/api/v1/[[...path]]/route.ts</code> to FastAPI on <code>127.0.0.1:8000</code> by default).
        </Typography>
        <Divider sx={{ my: 3 }} />
        <Typography variant="subtitle1" fontWeight={600} gutterBottom>
          Table density
        </Typography>
        <Stack direction="row" spacing={1} alignItems="center">
          <Typography variant="body2" color="text.secondary">
            Current: <strong>{density}</strong> - toggle from the toolbar (compact rows icon).
          </Typography>
        </Stack>
        <Divider sx={{ my: 3 }} />
        <Typography variant="subtitle1" fontWeight={600} gutterBottom>
          Appearance
        </Typography>
        <Stack direction="row" spacing={1} alignItems="center">
          <Typography variant="body2" color="text.secondary" data-testid="settings-color-mode">
            Current: <strong>{colorMode}</strong> - toggle from the toolbar (sun / moon icon). Preference is kept in this browser.
          </Typography>
        </Stack>

        <Divider sx={{ my: 3 }} />
        <Typography variant="subtitle1" fontWeight={600} gutterBottom data-testid="tenant-profile-heading">
          Commercial tenant profile
        </Typography>
        <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
          Tenant-variable commercial policy (BACKLOG-096). These four answers are onboarding
          decisions, not application law - do not assume they match another tenant. Saved
          overrides persist to <code>tenant_profiles/&lt;tenant_id&gt;.json</code> on the API host;
          unset fields fall back to the module defaults shown below.
        </Typography>
        {tenantProfileQuery.isError ? (
          <Alert severity="error" data-testid="tenant-profile-load-error">
            {safeDisplayError(tenantProfileQuery.error)}
          </Alert>
        ) : (
          <Stack spacing={2} maxWidth={480} data-testid="tenant-profile-form">
            {profileSaveError ? (
              <Alert severity="error" data-testid="tenant-profile-save-error">{profileSaveError}</Alert>
            ) : null}
            {profileSaveOk ? (
              <Alert severity="success" data-testid="tenant-profile-save-ok">{profileSaveOk}</Alert>
            ) : null}
            {!isAdmin ? (
              <Alert severity="info">Admin role required to edit - showing current values read-only.</Alert>
            ) : null}
            <FormControl fullWidth disabled={!isAdmin}>
              <InputLabel id="tenant-profile-constraint-axis-label">Constraint axis (Q-001)</InputLabel>
              <Select
                labelId="tenant-profile-constraint-axis-label"
                label="Constraint axis (Q-001)"
                value={constraintAxis}
                onChange={(ev) => setConstraintAxis(ev.target.value as ConstraintAxis)}
                inputProps={{ 'data-testid': 'tenant-profile-constraint-axis' }}
              >
                {CONSTRAINT_AXIS_OPTIONS.map((v) => <MenuItem key={v} value={v}>{v}</MenuItem>)}
              </Select>
            </FormControl>
            <FormControl fullWidth disabled={!isAdmin}>
              <InputLabel id="tenant-profile-over-budget-action-label">Over-budget action</InputLabel>
              <Select
                labelId="tenant-profile-over-budget-action-label"
                label="Over-budget action"
                value={overBudgetAction}
                onChange={(ev) => setOverBudgetAction(ev.target.value as OverBudgetAction)}
                inputProps={{ 'data-testid': 'tenant-profile-over-budget-action' }}
              >
                {OVER_BUDGET_ACTION_OPTIONS.map((v) => <MenuItem key={v} value={v}>{v}</MenuItem>)}
              </Select>
            </FormControl>
            <FormControl fullWidth disabled={!isAdmin}>
              <InputLabel id="tenant-profile-claim-back-label">Claim back support below zero</InputLabel>
              <Select
                labelId="tenant-profile-claim-back-label"
                label="Claim back support below zero"
                value={claimBack}
                onChange={(ev) => setClaimBack(ev.target.value as ClaimBack)}
                inputProps={{ 'data-testid': 'tenant-profile-claim-back' }}
              >
                <MenuItem value="off">Off</MenuItem>
                <MenuItem value="on">On</MenuItem>
              </Select>
              <FormHelperText>
                Turn this on only if your company claims the money back when the support on a promotion line comes out below
                zero; otherwise such a line counts as 0.
              </FormHelperText>
            </FormControl>
            <FormControl fullWidth disabled={!isAdmin}>
              <InputLabel id="tenant-profile-reservation-source-label">Reservation source</InputLabel>
              <Select
                labelId="tenant-profile-reservation-source-label"
                label="Reservation source"
                value={reservationSource}
                onChange={(ev) => setReservationSource(ev.target.value as ReservationSource)}
                inputProps={{ 'data-testid': 'tenant-profile-reservation-source' }}
              >
                {RESERVATION_SOURCE_OPTIONS.map((v) => <MenuItem key={v} value={v}>{v}</MenuItem>)}
              </Select>
            </FormControl>
            <FormControl fullWidth disabled={!isAdmin}>
              <InputLabel id="tenant-profile-pm-attribution-mode-label">PM attribution mode</InputLabel>
              <Select
                labelId="tenant-profile-pm-attribution-mode-label"
                label="PM attribution mode"
                value={pmAttributionMode}
                onChange={(ev) => setPmAttributionMode(ev.target.value as PmAttributionMode)}
                inputProps={{ 'data-testid': 'tenant-profile-pm-attribution-mode' }}
              >
                {PM_ATTRIBUTION_MODE_OPTIONS.map((v) => <MenuItem key={v} value={v}>{v}</MenuItem>)}
              </Select>
            </FormControl>
            <FormControl fullWidth disabled={!isAdmin}>
              <InputLabel id="tenant-profile-line-identifier-label">Line identifier</InputLabel>
              <Select
                labelId="tenant-profile-line-identifier-label"
                label="Line identifier"
                value={lineIdentifierPreference}
                onChange={(ev) => setLineIdentifierPreference(ev.target.value as LineIdentifierPreference)}
                inputProps={{ 'data-testid': 'tenant-profile-line-identifier' }}
              >
                {LINE_IDENTIFIER_OPTIONS.map((v) => <MenuItem key={v} value={v}>{LINE_IDENTIFIER_LABELS[v]}</MenuItem>)}
              </Select>
            </FormControl>
            <FormControl fullWidth disabled={!isAdmin}>
              <InputLabel id="tenant-profile-reporting-cadence-label">Reporting cadence (WoC)</InputLabel>
              <Select
                labelId="tenant-profile-reporting-cadence-label"
                label="Reporting cadence (WoC)"
                value={reportingCadence}
                onChange={(ev) => setReportingCadence(ev.target.value as ReportingCadence)}
                inputProps={{ 'data-testid': 'tenant-profile-reporting-cadence' }}
              >
                {REPORTING_CADENCE_OPTIONS.map((v) => <MenuItem key={v} value={v}>{v}</MenuItem>)}
              </Select>
            </FormControl>
            <TextField
              label="WoC minimum velocity days"
              type="number"
              value={wocMinVelocityDays}
              onChange={(ev) => setWocMinVelocityDays(Number(ev.target.value))}
              disabled={!isAdmin}
              fullWidth
              helperText="Thin history below this writes NULL cover (clamp 28-90). Default 90."
              inputProps={{ 'data-testid': 'tenant-profile-woc-min-velocity-days', min: 28, max: 90 }}
            />
            <TextField
              label="VAT rate"
              type="number"
              value={vatRatePct}
              onChange={(ev) => setVatRatePct(ev.target.value)}
              disabled={!isAdmin}
              fullWidth
              placeholder="Not set"
              helperText="As a fraction of 1. Used for rows that carry no country. Not set means those show as not configured."
              inputProps={{ 'data-testid': 'tenant-profile-vat-rate', min: 0, max: 0.99, step: 0.005 }}
            />
            <TextField
              label="Below SRP tolerance"
              type="number"
              value={belowSrpTolerance}
              onChange={(ev) => setBelowSrpTolerance(ev.target.value)}
              disabled={!isAdmin}
              fullWidth
              placeholder="Not set"
              helperText="Currency units a shelf price must be under SRP before it counts as below. Not set means that comparison is not configured. 0 means any amount under."
              inputProps={{ 'data-testid': 'tenant-profile-below-srp-tolerance', min: 0, step: 0.01 }}
            />
            <TextField
              label="Planner margin floor"
              type="number"
              value={marginFloor}
              onChange={(ev) => setMarginFloor(ev.target.value)}
              disabled={!isAdmin}
              fullWidth
              placeholder="Not set"
              helperText="As a fraction of 1. The planner flags a price that leaves a dealer less than this. It never blocks. Not set means the check is off."
              inputProps={{ 'data-testid': 'tenant-profile-planner-margin-floor', min: 0.001, max: 0.99, step: 0.005 }}
            />
            <LocaleSettingsFields
              disabled={!isAdmin}
              currencyCode={currencyCode}
              onCurrencyCode={setCurrencyCode}
              monitoredCurrencies={monitoredCurrencies}
              onMonitoredCurrencies={setMonitoredCurrencies}
              reportingTimezone={reportingTimezone}
              onReportingTimezone={setReportingTimezone}
              monitoredTimezones={monitoredTimezones}
              onMonitoredTimezones={setMonitoredTimezones}
              formattingLocale={formattingLocale}
              onFormattingLocale={setFormattingLocale}
              vatRows={vatRows}
              onVatRows={setVatRows}
              isoCountries={isoCountries}
              isoCountriesStatus={isoCountriesStatus}
            />
            {MARGIN_FIELDS.map((field) => (
              <TextField
                key={field.key}
                label={field.label}
                type="number"
                value={margins[field.key]}
                onChange={(ev) => setMargins((prev) => ({ ...prev, [field.key]: ev.target.value }))}
                disabled={!isAdmin}
                fullWidth
                placeholder="Not set"
                helperText="As a fraction of 1, all three together. Used for support comparisons, and for the case-line margin of a customer with no terms. The budget reservation does not use it: it uses each customer's and distributor's own terms."
                inputProps={{ 'data-testid': field.testId, min: 0, max: 0.99, step: 0.005 }}
              />
            ))}
            <UsedPromotionTypes
              refreshProfile={false}
              onSaved={(name) =>
                setPromotionTypesText((prev) => {
                  const lines = prev.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
                  return lines.includes(name) ? prev : [...lines, name].join('\n');
                })
              }
            />
            <TextField
              label="Promotion types"
              value={promotionTypesText}
              onChange={(ev) => setPromotionTypesText(ev.target.value)}
              disabled={!isAdmin}
              fullWidth
              multiline
              minRows={3}
              placeholder="Not set"
              helperText="One name per line. Case create, the planner and monitored-listing promos use this list. Empty means not configured."
              inputProps={{ 'data-testid': 'tenant-profile-promotion-types' }}
            />
            <TextField
              label="Channels"
              value={channelsText}
              onChange={(ev) => setChannelsText(ev.target.value)}
              disabled={!isAdmin}
              fullWidth
              multiline
              minRows={2}
              placeholder="Not set"
              helperText="One channel per line. Empty means not configured."
              inputProps={{ 'data-testid': 'tenant-profile-channels' }}
            />
            <TextField
              label="Promotion type for cases made from slow stock"
              value={stockPromoteType}
              onChange={(ev) => setStockPromoteType(ev.target.value)}
              disabled={!isAdmin}
              fullWidth
              placeholder="Not set"
              helperText="When someone promotes, moves or returns slow or unsold stock, CIP makes a case with this promotion type. It must be one of the promotion types above. Empty: those actions cannot make a case. This is not about Stock PP."
              inputProps={{ 'data-testid': 'tenant-profile-stock-promote-type' }}
            />
            <TextField
              label="Lineup export - Net requirement sheet"
              value={exportNetReqSheet}
              onChange={(ev) => setExportNetReqSheet(ev.target.value)}
              disabled={!isAdmin}
              fullWidth
              helperText="Workbook sheet title for net-requirement export (Lane B)."
              inputProps={{ 'data-testid': 'tenant-profile-export-net-req-sheet' }}
            />
            <TextField
              label="Lineup export - Draft lineup sheet"
              value={exportDraftSheet}
              onChange={(ev) => setExportDraftSheet(ev.target.value)}
              disabled={!isAdmin}
              fullWidth
              helperText="Workbook sheet title for draft lineup export."
              inputProps={{ 'data-testid': 'tenant-profile-export-draft-sheet' }}
            />
            <Typography variant="body2" color="text.secondary">
              Draft lineup export columns (canonical field → tenant header). Reorder or rename; field ids stay CIP.
            </Typography>
            {exportColumns.map((col, idx) => (
              <Stack key={col.field} direction="row" spacing={1} alignItems="center">
                <TextField size="small" label="Field" value={col.field} disabled sx={{ width: 200 }} />
                <TextField
                  size="small"
                  label="Header"
                  value={col.header}
                  disabled={!isAdmin}
                  onChange={(ev) => {
                    const next = [...exportColumns];
                    next[idx] = { ...next[idx], header: ev.target.value };
                    setExportColumns(next);
                  }}
                  fullWidth
                  inputProps={{ 'data-testid': `tenant-profile-export-col-header-${col.field}` }}
                />
                <Button
                  size="small"
                  disabled={!isAdmin || idx === 0}
                  onClick={() => {
                    if (idx === 0) return;
                    const next = [...exportColumns];
                    [next[idx - 1], next[idx]] = [next[idx], next[idx - 1]];
                    setExportColumns(next);
                  }}
                >Up</Button>
                <Button
                  size="small"
                  disabled={!isAdmin || idx === exportColumns.length - 1}
                  onClick={() => {
                    if (idx >= exportColumns.length - 1) return;
                    const next = [...exportColumns];
                    [next[idx + 1], next[idx]] = [next[idx], next[idx + 1]];
                    setExportColumns(next);
                  }}
                >Down</Button>
              </Stack>
            ))}
            {isAdmin ? (
              <Box>
                <Button
                  variant="contained"
                  disabled={tenantProfileMutation.isPending || tenantProfileQuery.isPending}
                  onClick={() => {
                    setProfileSaveOk(null);
                    setProfileSaveError(null);
                    tenantProfileMutation.mutate();
                  }}
                  data-testid="tenant-profile-save"
                >
                  {tenantProfileMutation.isPending ? 'Saving.' : 'Save tenant profile'}
                </Button>
              </Box>
            ) : null}
            {tenantProfileQuery.data ? (
              <Typography variant="caption" color="text.disabled">
                Overrides currently set: {tenantProfileQuery.data.overrides_present.length > 0
                  ? tenantProfileQuery.data.overrides_present.join(', ')
                  : 'none (using module defaults)'}
              </Typography>
            ) : null}
          </Stack>
        )}

        {otherPanels}

        <Divider sx={{ my: 3 }} />
        <Typography variant="subtitle1" fontWeight={600} gutterBottom>Developer: wipe database</Typography>
        <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
          Removes <strong>every row</strong> in all application tables (same as{' '}
          <code>python scripts/wipe_database.py</code> in the API repo). Schema stays; upload files on disk are
          unchanged. Restart the Celery worker after a wipe if you use background jobs.
        </Typography>
        {wipeStatusPending ? (
          <Typography variant="body2" color="text.secondary">Checking whether database wipe is available on this API.</Typography>
        ) : wipeStatus?.fetch_error ? (
          <Stack spacing={2}>
            <Alert severity="error">
              Could not read wipe status from <code>{apiDisplay}</code>: {wipeStatus.fetch_error}
              {wipeStatus.fetch_error.startsWith('404 ') ? (
                <Typography variant="body2" sx={{ mt: 1 }}>
                  A <strong>404</strong> here usually means the process on <code>127.0.0.1:8000</code> (or your proxy
                  target) is <strong>not the API from this repository</strong>, or it is an <strong>older uvicorn</strong>{' '}
                  still holding the port. Run <code>pnpm dev:api</code> from a clean port (it refuses to start if the
                  port serves the wrong OpenAPI), or stop Docker/other Python on that port, then reload Settings.
                </Typography>
              ) : (
                <Typography variant="body2" sx={{ mt: 1 }}>
                  If other pages load data, compare <code>NEXT_PUBLIC_API_URL</code> (build-time) to the API you are
                  actually running, and ensure this API version includes <code>GET /api/v1/dev/database-wipe</code>{' '}
                  (CORS must allow your web origin and Authorization headers).
                </Typography>
              )}
            </Alert>
            <Alert severity="warning">
              Wipe via the UI stays <strong>off</strong> until the status call succeeds. You can still wipe from a
              shell: <code>pnpm docker:db:wipe</code> / <code>pnpm docker:db:wipe:run</code>, or run{' '}
              <code>python scripts/wipe_database.py</code> from <code>apps/api</code> against your Postgres URL.
            </Alert>
          </Stack>
        ) : wipeStatus?.wipe_enabled ? (
          <>
            <Alert severity="error" sx={{ mb: 2 }}>
              Wipe is <strong>enabled</strong> on this API (<code>ALLOW_DB_WIPE=true</code>). Do not use on shared or
              production databases.
            </Alert>
            <Button variant="outlined" color="error" onClick={() => setWipeOpen(true)}>Open wipe confirmation.</Button>
          </>
        ) : (
          <Alert severity="warning">
            Wipe via the UI is <strong>disabled</strong> (<code>ALLOW_DB_WIPE</code> is not set on the API). On the API
            host, set <code>ALLOW_DB_WIPE=true</code>, restart the API, then reload this page. For Docker, uncomment{' '}
            <code>ALLOW_DB_WIPE</code> under the <code>api</code> service in <code>infra/docker/docker-compose.yml</code>{' '}
            or use <code>pnpm docker:db:wipe</code> / <code>pnpm docker:db:wipe:run</code> from the repo root instead.
          </Alert>
        )}
      </Paper>

      <Dialog open={wipeOpen} onClose={() => !wipeMutation.isPending && setWipeOpen(false)} maxWidth="sm" fullWidth>
        <DialogTitle>Wipe all application data?</DialogTitle>
        <DialogContent>
          <Typography variant="body2" sx={{ mb: 2 }}>
            This cannot be undone. Type the following phrase exactly (case-sensitive) to enable the button:
          </Typography>
          <Paper variant="outlined" sx={{ p: 1.5, mb: 2, bgcolor: 'action.hover' }}>
            <Typography variant="body2" fontFamily="monospace">{WIPE_CONFIRM_PHRASE}</Typography>
          </Paper>
          <TextField
            fullWidth
            label="Confirmation phrase"
            value={wipePhrase}
            onChange={(e) => setWipePhrase(e.target.value)}
            disabled={wipeMutation.isPending}
            autoComplete="off"
          />
          {wipeMutation.isError ? (
            <Alert severity="error" sx={{ mt: 2 }}>
              {wipeMutation.error instanceof Error ? wipeMutation.error.message : String(wipeMutation.error)}
            </Alert>
          ) : null}
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setWipeOpen(false)} disabled={wipeMutation.isPending}>Cancel</Button>
          <Button
            variant="contained"
            color="error"
            disabled={!phraseOk || wipeMutation.isPending}
            onClick={() => wipeMutation.mutate()}
          >
            {wipeMutation.isPending ? 'Wiping.' : 'Wipe database'}
          </Button>
        </DialogActions>
      </Dialog>
    </AdminChrome>
  );
}
