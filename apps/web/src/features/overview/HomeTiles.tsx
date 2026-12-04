'use client';

import AddIcon from '@mui/icons-material/Add';
import DragIndicatorIcon from '@mui/icons-material/DragIndicator';
import { Box, Button, Link, Paper, Stack, Typography } from '@mui/material';
import { useTheme } from '@mui/material/styles';
import NextLink from 'next/link';
import { useEffect, useRef, type ReactNode } from 'react';

import type { BriefSignal } from '@/features/brief/BriefSignalRow';
import { useDashboardLayoutKey } from '@/features/dashboards/DashboardGrid';
import { ActionButton } from '@/features/workbench-ui/ActionButton';
import { Panel, PanelRow } from '@/features/workbench-ui/Panel';

import { attentionAge } from './homeDashboard';

export type SavedReportItem = {
  id: number;
  name: string;
  visibility?: string;
  overview_pinned?: boolean;
};

/**
 * A built-in tile in the home grid. In edit mode a grip sits over the top-right corner (the grid drags by it, and arrow
 * keys on it move the tile). Panel has no grip slot, and Stock health is used elsewhere, so the frame adds it rather
 * than each panel.
 */
export function HomeTileFrame({ tileKey, label, editing, children }: { tileKey: string; label: string; editing: boolean; children: ReactNode }) {
  const onLayoutKey = useDashboardLayoutKey();
  // Never scrolls or draws past its box: a tile is sized to its content, and a long list scrolls inside its panel.
  return (
    <Box sx={{ position: 'relative', height: '100%', minWidth: 0, overflow: 'hidden', borderRadius: 1.5 }} data-testid={`home-tile-${tileKey}`}>
      {children}
      {editing ? (
        <Box
          component="span"
          className="dashboard-widget-drag"
          role="button"
          tabIndex={0}
          aria-label={`Move ${label}. Arrow keys move it. Shift and arrow keys resize it.`}
          aria-keyshortcuts="ArrowLeft ArrowRight ArrowUp ArrowDown"
          onKeyDown={onLayoutKey ? (event) => onLayoutKey(tileKey, event) : undefined}
          data-testid={`home-tile-drag-${tileKey}`}
          sx={{
            position: 'absolute',
            top: 8,
            right: 8,
            display: 'inline-flex',
            p: 0.25,
            borderRadius: 1,
            cursor: 'grab',
            color: 'text.secondary',
            bgcolor: 'background.paper',
            border: 1,
            borderColor: 'divider',
            '&:focus-visible': { outline: '2px solid', outlineColor: 'primary.main', outlineOffset: 1 },
          }}
        >
          <DragIndicatorIcon fontSize="small" />
        </Box>
      ) : null}
    </Box>
  );
}

/** Up to this much of a tile's bottom padding may fall outside its box, so a tile is not given a whole extra row for it. */
const FIT_PAD_SLACK_PX = 6;

/**
 * Pixels a tile needs to show all of its content: everything above the `[data-fit-content]` element, the element's own
 * height (it is never stretched to its box), and what sits below its container (card footer, borders, padding), less
 * up to FIT_PAD_SLACK_PX of trailing padding. Null when the tile has no such element.
 */
export function naturalHeight(root: HTMLElement): number | null {
  const marker = root.querySelector<HTMLElement>('[data-fit-content]');
  const host = marker?.parentElement;
  if (!marker || !host) return null;
  const rootBox = root.getBoundingClientRect();
  const hostBox = host.getBoundingClientRect();
  const markerBox = marker.getBoundingClientRect();
  const hostStyle = window.getComputedStyle(host);
  const markerStyle = window.getComputedStyle(marker);
  const above = markerBox.top + host.scrollTop - rootBox.top;
  const hostPad = parseFloat(hostStyle.paddingBottom) || 0;
  const below = rootBox.bottom - hostBox.bottom + hostPad + (parseFloat(markerStyle.marginBottom) || 0);
  const slack = Math.min(FIT_PAD_SLACK_PX, hostPad + (parseFloat(markerStyle.paddingBottom) || 0));
  return Math.ceil(above + marker.offsetHeight + below - slack);
}

/**
 * Measures the tile it wraps (`naturalHeight`) and reports it as `onFit(fitKey, px)`: on mount, whenever the content
 * changes (new data, a loading state ending) and whenever its width changes. Where the browser has no ResizeObserver
 * (tests) it measures once. A new component: DashboardGrid's `useBoxHeight` measures the box a card is given, not the
 * height its content needs, so it could not size a tile.
 */
export function FitBox({ fitKey, onFit, children }: { fitKey: string; onFit: (key: string, px: number) => void; children: ReactNode }) {
  const ref = useRef<HTMLDivElement | null>(null);
  const report = useRef(onFit);
  report.current = onFit;
  useEffect(() => {
    const el = ref.current;
    if (!el) return undefined;
    let frame = 0;
    let marker: Element | null = null;
    const ro = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(() => schedule());
    const measure = () => {
      frame = 0;
      const next = el.querySelector('[data-fit-content]');
      if (next !== marker) {
        if (marker) ro?.unobserve(marker);
        marker = next;
        if (marker) ro?.observe(marker);
      }
      const px = naturalHeight(el);
      if (px != null && px > 0) report.current(fitKey, px);
    };
    function schedule() {
      if (!frame) frame = window.requestAnimationFrame(measure);
    }
    ro?.observe(el);
    const mo = typeof MutationObserver === 'undefined' ? null : new MutationObserver(() => schedule());
    mo?.observe(el, { childList: true, subtree: true, characterData: true });
    measure();
    return () => {
      if (frame) window.cancelAnimationFrame(frame);
      ro?.disconnect();
      mo?.disconnect();
    };
  }, [fitKey]);
  return (
    <Box ref={ref} sx={{ height: '100%', minWidth: 0 }} data-testid={`home-fit-${fitKey}`}>
      {children}
    </Box>
  );
}

/** Owner and age of an attention item, or null when both are unknown (an "Unassigned · Age unavailable" line says nothing). */
export function attentionMeta(s: Pick<BriefSignal, 'owner_label' | 'age_at' | 'age_basis'>): string | null {
  const owner = s.owner_label?.trim() || null;
  const ageKnown = Boolean(s.age_at && s.age_basis && Number.isFinite(Date.parse(s.age_at)));
  if (!owner && !ageKnown) return null;
  return [owner ?? 'Unassigned', attentionAge(s.age_at, s.age_basis)].join(' · ');
}

function severityTone(s: BriefSignal): 'error' | 'warning' | 'primary' {
  if (s.severity === 'stop') return 'error';
  if (s.severity === 'warn') return 'warning';
  return 'primary';
}

const SEVERITY_WORD: Record<BriefSignal['severity'], string> = { stop: 'Urgent', warn: 'Warning', ok: 'Informational' };

/** Needs attention (spec B8): ranked items three across on a wide screen, one on a phone; one Review link each. */
export function NeedsAttentionTile({
  signals,
  loading,
  unavailable,
}: {
  signals: BriefSignal[];
  loading: boolean;
  unavailable: boolean;
}) {
  const theme = useTheme();
  const urgent = signals.filter((s) => s.severity === 'stop' || s.severity === 'warn');
  const informational = signals.filter((s) => s.severity === 'ok');
  const ordered = [...urgent, ...informational];
  return (
    <Panel
      title="Needs attention"
      subtitle={
        loading
          ? 'Loading live signals.'
          : unavailable
            ? 'Attention signals are not available yet'
            : `${urgent.length} urgent · ${informational.length} informational`
      }
      flush
    >
      <Box data-testid="attention-zone" data-fit-content sx={{ px: '14px', pb: 1.25, display: 'flex', flexDirection: 'column', gap: 1 }}>
        {loading ? (
          <Typography variant="body2" color="text.secondary">
            Loading attention.
          </Typography>
        ) : unavailable ? (
          <Typography variant="body2" color="text.secondary">
            Could not load attention signals.
          </Typography>
        ) : ordered.length === 0 ? (
          <Typography variant="body2" color="text.secondary">
            Nothing outstanding.
          </Typography>
        ) : (
          <Box
            component="ol"
            data-testid="attention-items"
            sx={{
              m: 0,
              p: 0,
              listStyle: 'none',
              display: 'grid',
              gap: 1,
              gridTemplateColumns: { xs: 'minmax(0, 1fr)', md: 'repeat(2, minmax(0, 1fr))', lg: 'repeat(3, minmax(0, 1fr))' },
            }}
          >
            {ordered.map((s, i) => {
              const tone = severityTone(s);
              const meta = attentionMeta(s);
              // The item's own action from the API ("Open Stock · Cover"); "Review" only when it has none (board F).
              const action = s.action_label?.trim() || 'Review';
              return (
                <Box
                  component="li"
                  key={s.id}
                  data-testid={`attention-item-${s.id}`}
                  sx={{ display: 'flex', flexDirection: 'column', gap: 0.5, p: 1.25, border: 1, borderColor: 'divider', borderRadius: 1.5, minWidth: 0 }}
                >
                  <Stack direction="row" spacing={1} alignItems="flex-start">
                    <Typography component="span" sx={{ fontSize: 11, fontWeight: 650, color: 'text.secondary', fontVariantNumeric: 'tabular-nums', minWidth: 14, lineHeight: '18px' }}>
                      {i + 1}
                    </Typography>
                    <Box
                      component="span"
                      role="img"
                      aria-label={SEVERITY_WORD[s.severity]}
                      sx={{ width: 8, height: 8, mt: '5px', flexShrink: 0, borderRadius: '2px', bgcolor: theme.palette[tone].main }}
                    />
                    <Typography component="span" sx={{ flex: 1, minWidth: 0, fontSize: 13, fontWeight: 600, lineHeight: '18px', overflowWrap: 'anywhere' }}>
                      {s.title}
                    </Typography>
                    {s.meta ? (
                      <Typography component="span" sx={{ fontSize: 13, fontWeight: 650, fontVariantNumeric: 'tabular-nums', flexShrink: 0, lineHeight: '18px' }}>
                        {s.meta}
                      </Typography>
                    ) : null}
                  </Stack>
                  {s.detail ? (
                    <Typography sx={{ fontSize: 12, color: 'text.secondary', overflowWrap: 'anywhere', pl: '30px' }}>{s.detail}</Typography>
                  ) : null}
                  {meta ? (
                    <Typography sx={{ fontSize: 11, color: 'text.secondary', pl: '30px' }} data-testid={`attention-meta-${s.id}`}>
                      {meta}
                    </Typography>
                  ) : null}
                  <Box sx={{ mt: 'auto', pl: '30px', pt: 0.25 }}>
                    <ActionButton href={s.action_href} aria-label={`${action}: ${s.title}`} data-testid={`attention-review-${s.id}`}>
                      {action}
                    </ActionButton>
                  </Box>
                </Box>
              );
            })}
          </Box>
        )}
        <Typography sx={{ fontSize: 11, color: 'text.secondary' }} data-testid="attention-footer">
          Each action opens the work. Nothing is approved here.
        </Typography>
      </Box>
    </Panel>
  );
}

export function PinnedReportsTile({
  reports,
  unavailable,
  onUnpin,
}: {
  reports: SavedReportItem[];
  unavailable: boolean;
  onUnpin: (id: number) => void;
}) {
  const pinned = reports.filter((r) => r.overview_pinned);
  return (
    <Panel
      title="Pinned reports"
      subtitle="Reports you pinned. Each person has their own list."
      actions={
        <Link component={NextLink} href="/reports" underline="hover" data-testid="overview-all-reports" sx={{ mr: 3.5, fontSize: 13, fontWeight: 600 }}>
          All reports
        </Link>
      }
      flush
      scroll
    >
      <Stack spacing={0.25} sx={{ px: 1, pb: 1 }} data-testid="pinned-reports" data-fit-content>
        {unavailable ? (
          <Typography variant="body2" color="text.secondary" sx={{ px: 1.5, py: 1 }}>
            Saved reports are not available right now.
          </Typography>
        ) : pinned.length === 0 ? (
          <Typography variant="body2" color="text.secondary" sx={{ px: 1.5, py: 0.5 }}>
            Nothing pinned. Open All reports and choose Pin to Overview.
          </Typography>
        ) : (
          pinned.map((r) => (
            <Stack key={r.id} direction="row" alignItems="center" spacing={0.5} data-testid={`pinned-report-${r.id}`}>
              <Box sx={{ flex: 1, minWidth: 0 }}>
                <PanelRow severity="neutral" primary={r.name} secondary={r.visibility === 'published' ? 'Shared' : 'Only you'} href="/reports" />
              </Box>
              <Button size="small" variant="text" onClick={() => onUnpin(r.id)} data-testid={`unpin-report-${r.id}`}>
                Unpin
              </Button>
            </Stack>
          ))
        )}
      </Stack>
    </Panel>
  );
}

/** The target row with no targets yet: one slim line, not an empty box. */
export function NoTargetsLine() {
  return (
    <Typography sx={{ fontSize: 12, color: 'text.secondary' }} data-testid="overview-no-targets">
      No targets yet ·{' '}
      <Link component={NextLink} href="/dashboards/targets" underline="hover" sx={{ fontWeight: 600 }} data-testid="overview-add-target">
        Add a target →
      </Link>
    </Typography>
  );
}

/** The target row's last tile while it has one or two targets: where a person sets another, as tall as a target tile. */
export function AddTargetTile() {
  return (
    <Paper
      elevation={0}
      component={NextLink}
      href="/dashboards/targets"
      data-testid="overview-add-target"
      sx={{
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'flex-start',
        justifyContent: 'center',
        gap: 0.5,
        height: '100%',
        p: '13px 15px 12px',
        textDecoration: 'none',
        color: 'inherit',
        borderStyle: 'dashed',
        '&:hover': { bgcolor: 'action.hover' },
        '&:focus-visible': { outline: '2px solid', outlineColor: 'primary.main', outlineOffset: 2 },
      }}
    >
      <Stack direction="row" spacing={0.75} alignItems="center" sx={{ color: 'primary.main' }}>
        <AddIcon fontSize="small" />
        <Typography component="span" sx={{ fontSize: 13, fontWeight: 650 }}>
          Add a target
        </Typography>
      </Stack>
      <Typography sx={{ fontSize: 11, color: 'text.secondary' }}>
        Set a personal target on a figure and track it here.
      </Typography>
    </Paper>
  );
}
