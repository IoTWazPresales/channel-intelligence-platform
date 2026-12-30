'use client';

import CloudUploadOutlinedIcon from '@mui/icons-material/CloudUploadOutlined';
import DeleteOutlineIcon from '@mui/icons-material/DeleteOutline';
import FolderOpenOutlinedIcon from '@mui/icons-material/FolderOpenOutlined';
import RefreshOutlinedIcon from '@mui/icons-material/RefreshOutlined';
import {
  Alert,
  Box,
  Button,
  Chip,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  FormControl,
  FormControlLabel,
  Radio,
  RadioGroup,
  Stack,
  Switch,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableRow,
  TextField,
  Typography,
} from '@mui/material';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import {
  mergeStagedLineupFiles,
  type StagedLineupFile,
  stageLineupFilesFromList,
} from '@/features/commercial-planner/lineupBackfillArchivePath';
import {
  buildAutoBaseline,
  buildCumulativeStewardPayload,
  displayFieldsFromPreview,
  hasPendingStewardDeltas,
  mergeCollisionWinners,
  type AutoBaseline,
  refreshAutoBaseline,
  type StewardOverrides,
} from '@/features/commercial-planner/lineupBackfillStewardOverrides';
import { BulkLineup1hRederivationSection } from '@/features/commercial-planner/BulkLineup1hRederivationSection';
import { useProductLines } from '@/features/catalog/useProductLines';
import { registerClientBackgroundTask } from '@/features/background-tasks/backgroundTaskRegistry';
import { apiGet, apiPostFormData, safeDisplayError } from '@/lib/api';

const ACCEPT =
  '.csv,.xlsx,.xlsm,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,application/vnd.ms-excel.sheet.macroEnabled.12,text/csv';

type BackfillApplySummary = {
  applied?: number;
  skipped?: number;
  needs_attention?: unknown[];
};

type BackfillSessionView = {
  session_import_job_id: number;
  job_status?: string | null;
  job_stage?: string | null;
  apply?: BackfillApplySummary | null;
};

type CaseProposal = {
  proposal_key: string;
  filename: string;
  sheet_name: string;
  period_label: string | null;
  period_source_tier: string | null;
  period_flags: string[];
  business_unit: string | null;
  bu_report: {
    source_tier?: string | null;
    product_resolution_rate?: number | null;
    flags?: string[];
  };
  status: string;
  attention_reasons: string[];
  row_count: number;
  flags: string[];
};

type CollisionGroup = {
  supersession_group_key: string;
  winner_proposal_key: string;
  period_label?: string | null;
  customer_token?: string | null;
  business_unit?: string | null;
  members: Array<{ proposal_key: string; filename: string; sheet_name: string; row_count?: number }>;
};

type PreviewPayload = {
  session_import_job_id?: number | null;
  persisted?: boolean;
  preview: {
    session_import_job_id?: number;
    case_proposals: CaseProposal[];
    supersession_collisions: CollisionGroup[];
    catalogue_miss_worklist: Array<{ token: string; reference_count: number }>;
    totals: Record<string, number>;
  };
};

/** Why a proposal waits after a person changed its period or unit. */
const WAITS_FOR_A_PERSON: Record<string, string> = {
  several_units_in_changed_period: 'In this period the rows belong to several business units. Choose one.',
  same_case_as_other_rows_of_sheet:
    'Other rows of this sheet now belong to the same case. Applying both would drop one part, so neither is applied.',
};

function statusChip(status: string) {
  if (status === 'ready') return <Chip size="small" color="success" label="Ready" />;
  if (status === 'needs_attention') return <Chip size="small" color="warning" label="Needs attention" />;
  return <Chip size="small" variant="outlined" label={status} />;
}

/** Catalogue product-line codes, plus the current value if the catalogue no longer lists it. */
function buOptionCodes(codes: readonly string[], current: string): string[] {
  const upper = codes.map((c) => c.toUpperCase());
  return current && !upper.includes(current) ? [...upper, current] : upper;
}

function appendFolderPaths(fd: FormData, staged: StagedLineupFile[], globalFolderOverride: string) {
  const globalOverride = globalFolderOverride.trim();
  staged.forEach((s) => {
    fd.append('files', s.file);
    const folderPath = globalOverride || s.folderPath || '';
    fd.append('folder_paths', folderPath);
  });
}

export type BulkLineupBackfillDialogProps = {
  open: boolean;
  onClose: () => void;
};

export function BulkLineupBackfillDialog({ open, onClose }: BulkLineupBackfillDialogProps) {
  const qc = useQueryClient();
  const fileInputRef = useRef<HTMLInputElement>(null);
  const folderInputRef = useRef<HTMLInputElement>(null);
  // BU options and archive folder codes: every catalogue product line (D-g).
  const { codes: productLineCodes, isPending: productLinesPending } = useProductLines({ enabled: open });
  const [stagedFiles, setStagedFiles] = useState<StagedLineupFile[]>([]);
  const [folderPathOverride, setFolderPathOverride] = useState('');
  const [preview, setPreview] = useState<PreviewPayload | null>(null);
  const [confirmApply, setConfirmApply] = useState(false);
  const [periodOverrides, setPeriodOverrides] = useState<Record<string, string>>({});
  const [buOverrides, setBuOverrides] = useState<Record<string, string>>({});
  const [autoBaseline, setAutoBaseline] = useState<AutoBaseline>({});
  /** Proposals whose unit a person picked, also when they picked the one that was detected. */
  const [chosenUnits, setChosenUnits] = useState<ReadonlySet<string>>(() => new Set());
  const [collisionWinners, setCollisionWinners] = useState<Record<string, string>>({});
  const [loadNotice, setLoadNotice] = useState<string | null>(null);
  const [rederivationPreview, setRederivationPreview] = useState<{
    session_import_job_id?: number;
    preview: {
      rederivation_proposals: Array<{
        proposal_key: string;
        source_case_id: number;
        file_name: string | null;
        allocation_summary?: {
          source_total_units: number;
          q1_allocated_units: number;
          q2_allocated_units: number;
          allocation_flag: string;
        };
        q1_adjustment?: {
          planned_units_before: number;
          planned_units_after: number;
          po_link_count: number;
          customer_planned_before?: number | null;
          customer_planned_after_q1?: number | null;
          already_allocated?: boolean;
        };
        half_year_signal_source?: string;
      }>;
      supersession_collisions: CollisionGroup[];
      totals?: { eligible_cases?: number; collision_groups?: number };
    };
  } | null>(null);
  const [confirmRederivation, setConfirmRederivation] = useState(false);
  const [rederivationCollisionWinners, setRederivationCollisionWinners] = useState<Record<string, string>>({});
  const [rederivationApplyNotice, setRederivationApplyNotice] = useState<string | null>(null);
  const [applySession, setApplySession] = useState<{ sessionId: number; taskId?: string } | null>(null);

  const resetPreviewState = useCallback(() => {
    setPreview(null);
    setPeriodOverrides({});
    setBuOverrides({});
    setAutoBaseline({});
    setChosenUnits(new Set());
    setCollisionWinners({});
    setConfirmApply(false);
  }, []);

  const syncAfterFreshPreview = useCallback((data: PreviewPayload) => {
    const proposals = data.preview.case_proposals;
    setAutoBaseline(buildAutoBaseline(proposals));
    setChosenUnits(new Set());
    const periods: Record<string, string> = {};
    const bus: Record<string, string> = {};
    for (const p of proposals) {
      periods[p.proposal_key] = p.period_label ?? '';
      bus[p.proposal_key] = p.business_unit ?? '';
    }
    setPeriodOverrides(periods);
    setBuOverrides(bus);
    setCollisionWinners(mergeCollisionWinners(data.preview.supersession_collisions ?? [], {}));
  }, []);

  const syncAfterRerunPreview = useCallback((data: PreviewPayload, cumulativePayload: StewardOverrides) => {
    const proposals = data.preview.case_proposals;
    const display = displayFieldsFromPreview(proposals, cumulativePayload);
    setPeriodOverrides(display.periodOverrides);
    setBuOverrides(display.buOverrides);
    setAutoBaseline((prev) => refreshAutoBaseline(prev, proposals, cumulativePayload));
    setCollisionWinners((prev) =>
      mergeCollisionWinners(data.preview.supersession_collisions ?? [], prev),
    );
  }, []);

  const runPreview = useCallback(
    async (staged: StagedLineupFile[], overrides?: StewardOverrides) => {
      const fd = new FormData();
      appendFolderPaths(fd, staged, folderPathOverride);
      if (overrides && Object.keys(overrides).length) {
        fd.append('manual_overrides', JSON.stringify(overrides));
      }
      return apiPostFormData<PreviewPayload>('/api/v1/commercial-planner/lineup/bulk-backfill/preview', fd);
    },
    [folderPathOverride],
  );

  const previewMutation = useMutation({
    mutationFn: (staged: StagedLineupFile[]) => runPreview(staged),
    onSuccess: (data) => {
      setPreview(data);
      syncAfterFreshPreview(data);
    },
  });

  const rerunWithOverridesMutation = useMutation({
    mutationFn: async (staged: StagedLineupFile[]) => {
      const proposals = preview?.preview.case_proposals ?? [];
      const cumulativePayload = buildCumulativeStewardPayload(
        proposals,
        periodOverrides,
        buOverrides,
        autoBaseline,
        chosenUnits,
      );
      const data = await runPreview(
        staged,
        Object.keys(cumulativePayload).length ? cumulativePayload : undefined,
      );
      return { data, cumulativePayload };
    },
    onSuccess: ({ data, cumulativePayload }) => {
      setPreview(data);
      syncAfterRerunPreview(data, cumulativePayload);
    },
  });

  const applyMutation = useMutation({
    mutationFn: async (sessionId: number) => {
      const proposals = preview?.preview.case_proposals ?? [];
      const collisions = preview?.preview.supersession_collisions ?? [];
      const readyKeys = proposals.filter((p) => p.status === 'ready').map((p) => p.proposal_key);

      const supersessionConfirmations: Record<string, string> = {};
      for (const g of collisions) {
        const chosen = collisionWinners[g.supersession_group_key] ?? g.winner_proposal_key;
        supersessionConfirmations[g.supersession_group_key] = chosen;
      }

      const fd = new FormData();
      fd.append('session_import_job_id', String(sessionId));
      fd.append('confirm', 'true');
      fd.append('approved_proposal_keys', JSON.stringify(readyKeys));
      if (Object.keys(supersessionConfirmations).length) {
        fd.append('supersession_confirmations', JSON.stringify(supersessionConfirmations));
      }
      return apiPostFormData<{ task_id?: string; session_import_job_id: number }>(
        '/api/v1/commercial-planner/lineup/bulk-backfill/apply',
        fd,
      );
    },
    onSuccess: (data) => {
      if (data.task_id) {
        registerClientBackgroundTask({
          taskId: data.task_id,
          importJobId: data.session_import_job_id,
          kind: 'commercial_planner_bulk_lineup_apply',
          label: `Bulk lineup backfill (session ${data.session_import_job_id})`,
        });
      }
      void qc.invalidateQueries({ queryKey: ['background-tasks-active'] });
      setApplySession({
        sessionId: data.session_import_job_id,
        taskId: data.task_id,
      });
    },
  });

  const rederivationPreviewMutation = useMutation({
    mutationFn: async () => {
      const fd = new FormData();
      fd.append('persist_session', 'true');
      return apiPostFormData<{
        session_import_job_id?: number;
        preview: NonNullable<typeof rederivationPreview>['preview'];
      }>('/api/v1/commercial-planner/lineup/bulk-backfill/rederivation/preview', fd);
    },
    onSuccess: (data) => {
      setRederivationPreview(data);
      setRederivationApplyNotice(null);
      const winners: Record<string, string> = {};
      for (const g of data.preview.supersession_collisions ?? []) {
        const w = (g as { winner_member_key?: string }).winner_member_key ?? g.winner_proposal_key;
        if (w) winners[g.supersession_group_key] = w;
      }
      setRederivationCollisionWinners(winners);
    },
  });

  const rederivationApplyMutation = useMutation({
    mutationFn: async (sessionId: number) => {
      const proposals = rederivationPreview?.preview.rederivation_proposals ?? [];
      const keys = proposals.map((p) => p.proposal_key);
      const confirmations: Record<string, string> = {};
      for (const g of rederivationPreview?.preview.supersession_collisions ?? []) {
        const w =
          rederivationCollisionWinners[g.supersession_group_key] ??
          (g as { winner_member_key?: string }).winner_member_key ??
          g.winner_proposal_key;
        if (w) confirmations[g.supersession_group_key] = w;
      }
      const fd = new FormData();
      fd.append('session_import_job_id', String(sessionId));
      fd.append('confirm', 'true');
      fd.append('approved_proposal_keys', JSON.stringify(keys));
      if (Object.keys(confirmations).length) {
        fd.append('supersession_confirmations', JSON.stringify(confirmations));
      }
      return apiPostFormData<{ task_id?: string; session_import_job_id: number }>(
        '/api/v1/commercial-planner/lineup/bulk-backfill/rederivation/apply',
        fd,
      );
    },
    onSuccess: (data) => {
      if (data.task_id) {
        registerClientBackgroundTask({
          taskId: data.task_id,
          importJobId: data.session_import_job_id,
          kind: 'commercial_planner_bulk_lineup_apply',
          label: `1H re-derivation (session ${data.session_import_job_id})`,
        });
      }
      void qc.invalidateQueries({ queryKey: ['background-tasks-active'] });
      void qc.invalidateQueries({ queryKey: ['commercial-lineup-cases'] });
      setConfirmRederivation(false);
      setRederivationApplyNotice(
        `Re-derivation apply queued for session #${data.session_import_job_id}. ` +
          'Watch the activity bell (top right) for progress — results are written when the background task finishes. ' +
          'You can close this dialog; lineup cases update in the background.',
      );
    },
  });

  const sessionId = preview?.session_import_job_id ?? preview?.preview?.session_import_job_id;

  const applyStatusQuery = useQuery({
    queryKey: ['bulk-backfill-session', applySession?.sessionId],
    enabled: applySession != null,
    refetchOnWindowFocus: false,
    queryFn: ({ signal }) =>
      apiGet<BackfillSessionView>(
        `/api/v1/commercial-planner/lineup/bulk-backfill/preview/${applySession!.sessionId}`,
        { signal },
      ),
    refetchInterval: (query) => {
      const view = query.state.data;
      const status = String(view?.job_status ?? '').toLowerCase();
      if (view?.apply || status === 'completed' || status === 'completed_with_errors' || status === 'failed') {
        return false;
      }
      return 1500;
    },
  });
  const applySummary = applyStatusQuery.data?.apply ?? null;
  const applyFinished = applySummary != null;
  const rederivationSessionId = rederivationPreview?.session_import_job_id;

  const readyCount = useMemo(
    () => preview?.preview.case_proposals.filter((p) => p.status === 'ready').length ?? 0,
    [preview],
  );

  const hasPendingOverrides = useMemo(() => {
    if (!preview) return false;
    return hasPendingStewardDeltas(
      preview.preview.case_proposals,
      periodOverrides,
      buOverrides,
    );
  }, [preview, periodOverrides, buOverrides]);

  const collisionMemberKeys = useMemo(() => {
    const keys = new Set<string>();
    for (const g of preview?.preview.supersession_collisions ?? []) {
      for (const m of g.members) keys.add(m.proposal_key);
    }
    return keys;
  }, [preview]);

  const onAddFiles = useCallback(
    (list: FileList | null) => {
      if (!list?.length) return;
      const incoming = stageLineupFilesFromList(list, productLineCodes);
      if (!incoming.length) {
        setLoadNotice('No lineup spreadsheets found in selection (need .xlsx / .xlsm / .csv).');
        return;
      }
      setStagedFiles((prev) => mergeStagedLineupFiles(prev, incoming, 'append'));
      setLoadNotice(`Added ${incoming.length} file(s).`);
      resetPreviewState();
    },
    [productLineCodes, resetPreviewState],
  );

  const onSelectArchiveFolder = useCallback(
    (list: FileList | null) => {
      if (!list?.length) return;
      const incoming = stageLineupFilesFromList(list, productLineCodes);
      if (!incoming.length) {
        setLoadNotice('No lineup spreadsheets found under that folder.');
        return;
      }
      setStagedFiles((prev) => mergeStagedLineupFiles(prev, incoming, 'replace'));
      const withPaths = incoming.filter((s) => s.folderPath).length;
      setLoadNotice(
        `Loaded ${incoming.length} lineup file(s) from archive tree (${withPaths} with product-line/year/quarter paths).`,
      );
      resetPreviewState();
    },
    [productLineCodes, resetPreviewState],
  );

  useEffect(() => {
    if (!open) {
      setConfirmApply(false);
      setLoadNotice(null);
      setRederivationApplyNotice(null);
      setApplySession(null);
    }
  }, [open]);

  return (
    <Dialog open={open} onClose={onClose} maxWidth="lg" fullWidth>
      <DialogTitle>Bulk historical lineup backfill</DialogTitle>
      <DialogContent>
        <Stack spacing={2} sx={{ pt: 1 }}>
          {applySession ? (
            <Alert
              severity={
                applyFinished
                  ? applyStatusQuery.data?.job_status === 'completed_with_errors'
                    ? 'warning'
                    : 'success'
                  : 'info'
              }
              data-testid="bulk-backfill-apply-status"
            >
              {applyFinished ? (
                <Stack spacing={1}>
                  <Typography variant="body2">
                    Applied {applySummary?.applied ?? 0}, skipped {applySummary?.skipped ?? 0}. Session #
                    {applySession.sessionId}.
                  </Typography>
                  <Stack direction="row" spacing={1}>
                    <Button size="small" variant="contained" component="a" href="/admin/po-management">
                      Link POs
                    </Button>
                    <Button size="small" variant="outlined" component="a" href="/commercial-planner">
                      Review lineup cases
                    </Button>
                  </Stack>
                </Stack>
              ) : (
                <Typography variant="body2">
                  Applying session #{applySession.sessionId}. This dialog stays open. The activity bell shows the same
                  job.
                </Typography>
              )}
            </Alert>
          ) : null}

          <Typography variant="body2" color="text.secondary">
            Select your <strong>Product Lineup</strong> root once — all product-line folders are
            included. Period/BU paths are inferred from each file&apos;s place in the tree. Edit overrides
            after preview; nothing writes until you confirm apply.
          </Typography>

          <Box
            sx={{
              border: '1px dashed',
              borderColor: 'divider',
              borderRadius: 1,
              p: 2,
              textAlign: 'center',
            }}
          >
            <input
              ref={folderInputRef}
              type="file"
              // @ts-expect-error webkitdirectory is supported in Chromium/Edge folder picker
              webkitdirectory=""
              directory=""
              multiple
              hidden
              onChange={(e) => {
                onSelectArchiveFolder(e.target.files);
                e.target.value = '';
              }}
            />
            <input
              ref={fileInputRef}
              type="file"
              accept={ACCEPT}
              multiple
              hidden
              onChange={(e) => {
                onAddFiles(e.target.files);
                e.target.value = '';
              }}
            />
            <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1} justifyContent="center">
              <Button
                variant="contained"
                startIcon={<FolderOpenOutlinedIcon />}
                disabled={productLinesPending}
                onClick={() => folderInputRef.current?.click()}
              >
                Select archive folder
              </Button>
              <Button
                variant="outlined"
                startIcon={<CloudUploadOutlinedIcon />}
                onClick={() => fileInputRef.current?.click()}
              >
                Add individual files
              </Button>
            </Stack>
            <Typography variant="caption" color="text.secondary" display="block" sx={{ mt: 1 }}>
              Use <em>Select archive folder</em> on Product Lineup (or any parent) — not per-BU file picking.
            </Typography>
          </Box>

          {loadNotice && (
            <Alert severity="info" onClose={() => setLoadNotice(null)}>
              {loadNotice}
            </Alert>
          )}

          <TextField
            label="Override folder path for all files (optional)"
            placeholder="NB\2025\Q1 — only if not using archive folder picker"
            value={folderPathOverride}
            onChange={(e) => setFolderPathOverride(e.target.value)}
            size="small"
            fullWidth
          />

          {stagedFiles.length > 0 && (
            <Table size="small">
              <TableHead>
                <TableRow>
                  <TableCell>File</TableCell>
                  <TableCell>Inferred path</TableCell>
                  <TableCell align="right">Actions</TableCell>
                </TableRow>
              </TableHead>
              <TableBody>
                {stagedFiles.map((s, i) => (
                  <TableRow key={`${s.relativePath}-${i}`}>
                    <TableCell title={s.relativePath}>{s.file.name}</TableCell>
                    <TableCell>{s.folderPath ?? '—'}</TableCell>
                    <TableCell align="right">
                      <Button
                        size="small"
                        color="inherit"
                        startIcon={<DeleteOutlineIcon />}
                        onClick={() => {
                          setStagedFiles((prev) => prev.filter((_, j) => j !== i));
                          resetPreviewState();
                        }}
                      >
                        Remove
                      </Button>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}

          {previewMutation.isError && (
            <Alert severity="error">{safeDisplayError(previewMutation.error)}</Alert>
          )}
          {rerunWithOverridesMutation.isError && (
            <Alert severity="error">{safeDisplayError(rerunWithOverridesMutation.error)}</Alert>
          )}
          {applyMutation.isError && <Alert severity="error">{safeDisplayError(applyMutation.error)}</Alert>}

          {preview && (
            <>
              <Alert severity="info">
                Preview session #{sessionId ?? 'in-memory'}: {preview.preview.totals?.files ?? stagedFiles.length}{' '}
                files → {preview.preview.totals?.cases_ready ?? readyCount} ready cases,{' '}
                {preview.preview.totals?.cases_needs_attention ?? 0} needs attention,{' '}
                {preview.preview.totals?.collision_groups ?? 0} collision groups.
                {hasPendingOverrides && ' — steward overrides pending re-preview.'}
              </Alert>

              {preview.preview.supersession_collisions?.length > 0 && (
                <Box>
                  <Typography variant="subtitle2" gutterBottom>
                    Supersession collisions — pick winner (default: latest file)
                  </Typography>
                  {preview.preview.supersession_collisions.map((g) => (
                    <Box
                      key={g.supersession_group_key}
                      sx={{ mb: 2, p: 1.5, border: '1px solid', borderColor: 'divider', borderRadius: 1 }}
                    >
                      <Typography variant="body2" sx={{ mb: 1 }}>
                        {g.supersession_group_key}
                        {g.period_label ? ` · ${g.period_label}` : ''}
                        {g.business_unit ? ` · ${g.business_unit}` : ''}
                      </Typography>
                      <FormControl component="fieldset" size="small">
                        <RadioGroup
                          value={collisionWinners[g.supersession_group_key] ?? g.winner_proposal_key}
                          onChange={(e) =>
                            setCollisionWinners((prev) => ({
                              ...prev,
                              [g.supersession_group_key]: e.target.value,
                            }))
                          }
                        >
                          {g.members.map((m) => (
                            <FormControlLabel
                              key={m.proposal_key}
                              value={m.proposal_key}
                              control={<Radio size="small" />}
                              label={`${m.filename}${m.sheet_name ? ` / ${m.sheet_name}` : ''}${
                                m.proposal_key === g.winner_proposal_key ? ' (default)' : ''
                              }`}
                            />
                          ))}
                        </RadioGroup>
                      </FormControl>
                    </Box>
                  ))}
                </Box>
              )}

              <Table size="small">
                <TableHead>
                  <TableRow>
                    <TableCell>File / sheet</TableCell>
                    <TableCell>Period (override)</TableCell>
                    <TableCell>BU (override)</TableCell>
                    <TableCell>Rows</TableCell>
                    <TableCell>Status</TableCell>
                  </TableRow>
                </TableHead>
                <TableBody>
                  {preview.preview.case_proposals.map((p) => {
                    const inCollision = collisionMemberKeys.has(p.proposal_key);
                    const buValue = (buOverrides[p.proposal_key] ?? p.business_unit ?? '').toUpperCase();
                    return (
                      <TableRow
                        key={p.proposal_key}
                        sx={inCollision ? { bgcolor: 'action.hover' } : undefined}
                      >
                        <TableCell>
                          {p.filename}
                          {p.sheet_name ? ` / ${p.sheet_name}` : ''}
                          {inCollision && (
                            <Chip size="small" label="collision" sx={{ ml: 1 }} color="info" />
                          )}
                        </TableCell>
                        <TableCell>
                          <TextField
                            size="small"
                            value={periodOverrides[p.proposal_key] ?? p.period_label ?? ''}
                            onChange={(e) =>
                              setPeriodOverrides((prev) => ({
                                ...prev,
                                [p.proposal_key]: e.target.value,
                              }))
                            }
                            placeholder={p.period_label ?? 'e.g. Q1 2025'}
                            helperText={
                              p.period_source_tier && !periodOverrides[p.proposal_key]
                                ? `detected (${p.period_source_tier})`
                                : undefined
                            }
                            FormHelperTextProps={{ sx: { m: 0 } }}
                            sx={{ minWidth: 140 }}
                          />
                          {(p.period_flags ?? []).map((f) => (
                            <Chip key={f} size="small" label={f} sx={{ ml: 0.5, mt: 0.5 }} />
                          ))}
                        </TableCell>
                        <TableCell>
                          <TextField
                            size="small"
                            select
                            SelectProps={{ native: true }}
                            value={buValue}
                            onChange={(e) => {
                              setBuOverrides((prev) => ({
                                ...prev,
                                [p.proposal_key]: e.target.value,
                              }));
                              setChosenUnits((prev) => {
                                const next = new Set(prev);
                                if (e.target.value) next.add(p.proposal_key);
                                else next.delete(p.proposal_key);
                                return next;
                              });
                            }}
                            sx={{ minWidth: 88 }}
                          >
                            <option value="">—</option>
                            {buOptionCodes(productLineCodes, buValue).map((bu) => (
                              <option key={bu} value={bu}>
                                {bu}
                              </option>
                            ))}
                          </TextField>
                          {(p.bu_report?.flags ?? p.flags).map((f) => (
                            <Chip key={f} size="small" label={f} sx={{ ml: 0.5, mt: 0.5 }} />
                          ))}
                        </TableCell>
                        <TableCell>{p.row_count}</TableCell>
                        <TableCell>
                          {statusChip(p.status)}
                          {p.attention_reasons.filter((r) => WAITS_FOR_A_PERSON[r]).map((r) => (
                            <Typography key={r} variant="caption" display="block" color="text.secondary">
                              {WAITS_FOR_A_PERSON[r]}
                            </Typography>
                          ))}
                        </TableCell>
                      </TableRow>
                    );
                  })}
                </TableBody>
              </Table>

              {preview.preview.catalogue_miss_worklist?.length > 0 && (
                <Box>
                  <Typography variant="subtitle2">Referenced but not in catalogue (advisory)</Typography>
                  <Typography variant="body2" color="text.secondary">
                    {preview.preview.catalogue_miss_worklist
                      .slice(0, 8)
                      .map((w) => w.token)
                      .join(', ')}
                    {preview.preview.catalogue_miss_worklist.length > 8 ? '…' : ''}
                  </Typography>
                </Box>
              )}

              <FormControlLabel
                control={<Switch checked={confirmApply} onChange={(e) => setConfirmApply(e.target.checked)} />}
                label="I have reviewed the preview and approve applying ready cases only"
              />
            </>
          )}

          <BulkLineup1hRederivationSection
            preview={rederivationPreview?.preview ?? null}
            collisionWinners={rederivationCollisionWinners}
            onCollisionWinnerChange={(groupKey, memberKey) =>
              setRederivationCollisionWinners((prev) => ({ ...prev, [groupKey]: memberKey }))
            }
            applyNotice={rederivationApplyNotice}
            onDismissApplyNotice={() => setRederivationApplyNotice(null)}
            previewError={
              rederivationPreviewMutation.isError ? safeDisplayError(rederivationPreviewMutation.error) : null
            }
            applyError={rederivationApplyMutation.isError ? safeDisplayError(rederivationApplyMutation.error) : null}
            onPreview={() => rederivationPreviewMutation.mutate()}
            previewPending={rederivationPreviewMutation.isPending}
            confirmRederivation={confirmRederivation}
            onConfirmRederivationChange={setConfirmRederivation}
            onApply={() => rederivationSessionId && rederivationApplyMutation.mutate(rederivationSessionId)}
            applyPending={rederivationApplyMutation.isPending}
            canApply={
              !!rederivationSessionId &&
              !!rederivationPreview?.preview.rederivation_proposals?.some((p) => !p.q1_adjustment?.already_allocated)
            }
          />
        </Stack>
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>Close</Button>
        <Button
          variant="outlined"
          disabled={!stagedFiles.length || previewMutation.isPending}
          onClick={() => previewMutation.mutate(stagedFiles)}
        >
          {previewMutation.isPending ? <CircularProgress size={20} /> : 'Run preview'}
        </Button>
        <Button
          variant="outlined"
          color="secondary"
          disabled={
            !preview || !stagedFiles.length || rerunWithOverridesMutation.isPending || !hasPendingOverrides
          }
          startIcon={
            rerunWithOverridesMutation.isPending ? (
              <CircularProgress size={16} />
            ) : (
              <RefreshOutlinedIcon />
            )
          }
          onClick={() => rerunWithOverridesMutation.mutate(stagedFiles)}
        >
          Re-run with overrides
        </Button>
        <Button
          variant="contained"
          disabled={
            !sessionId ||
            !confirmApply ||
            readyCount === 0 ||
            applyMutation.isPending ||
            hasPendingOverrides ||
            applySession != null
          }
          onClick={() => sessionId && applyMutation.mutate(sessionId)}
        >
          {applyMutation.isPending ? <CircularProgress size={20} /> : `Apply ${readyCount} cases`}
        </Button>
      </DialogActions>
    </Dialog>
  );
}
