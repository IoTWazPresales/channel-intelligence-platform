'use client';

import LogoutOutlinedIcon from '@mui/icons-material/LogoutOutlined';
import MenuIcon from '@mui/icons-material/Menu';
import DarkModeOutlinedIcon from '@mui/icons-material/DarkModeOutlined';
import LightModeOutlinedIcon from '@mui/icons-material/LightModeOutlined';
import MoreHorizIcon from '@mui/icons-material/MoreHoriz';
import NotificationsNoneOutlinedIcon from '@mui/icons-material/NotificationsNoneOutlined';
import SearchIcon from '@mui/icons-material/Search';
import SettingsOutlinedIcon from '@mui/icons-material/SettingsOutlined';
import TerminalIcon from '@mui/icons-material/Terminal';
import ViewCompactOutlinedIcon from '@mui/icons-material/ViewCompactOutlined';
import {
  Badge,
  BottomNavigation,
  BottomNavigationAction,
  Box,
  Chip,
  Drawer,
  IconButton,
  Paper,
  Stack,
  Tooltip,
  Typography,
} from '@mui/material';
import Link from 'next/link';
import { usePathname, useRouter, useSearchParams } from 'next/navigation';
import { ReactNode, useCallback, useEffect, useMemo, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';

import { GlobalBackgroundTasksIndicator } from '@/features/background-tasks/GlobalBackgroundTasksIndicator';
import { DiscoveryRunNotice } from '@/features/market-listings/DiscoveryRunNotice';
import { LogDock } from '@/features/ops-logs/LogDock';
import { useLogDrawerStore } from '@/features/ops-logs/logDrawerStore';
import { useNewLogError } from '@/features/ops-logs/useNewLogError';
import { CapabilityRail, DOMAIN_ICONS, RAIL_WIDTH, domainBadgesFromSpine } from '@/features/shell/CapabilityRail';
import { CommandPalette } from '@/features/shell/CommandPalette';
import { railNavGroups, roleMayAccess } from '@/features/shell/navConfig';
import { activeNavGroup } from '@/features/shell/navPageChrome';
import { useNavQueryWarmup } from '@/features/shell/prefetch/useNavQueryWarmup';
import { useBriefSignals } from '@/features/shell/useBriefSignals';
import { ObservedTenantConfigNotice } from '@/features/workbench-ui/TenantConfigNotice';
import { MoneyFormatBridge, MoneyFormatScope, releaseTenantMoney } from '@/features/settings/MoneyFormatBridge';
import { useCurrentUser, useInvalidateCurrentUser, AUTH_ME_QUERY_KEY } from '@/features/shell/useCurrentUser';
import { apiPost } from '@/lib/api';
import { clearAuthToken } from '@/lib/authSession';
import { useUiStore } from '@/stores/uiStore';

function roleLabel(role: string | undefined | null): string {
  if (!role) return 'guest';
  return role.replace(/_/g, ' ');
}

/** Domains offered on the mobile bottom bar; the rest live behind "More" (the drawer). */
const MOBILE_PRIMARY = ['overview', 'stock', 'funding', 'data'];

export function AppShell({ title, children }: { title: string; children: ReactNode }) {
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const searchStr = searchParams.toString();
  const [mobileOpen, setMobileOpen] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const { density, setDensity, colorMode, setColorMode } = useUiStore((s) => s);
  const { data: me, isError: meError } = useCurrentUser();
  const invalidateMe = useInvalidateCurrentUser();
  const qc = useQueryClient();
  const [logoutBusy, setLogoutBusy] = useState(false);
  const role = me?.role ? String(me.role) : null;
  const isAdmin = roleMayAccess(role, ['admin']);
  const openLogs = useLogDrawerStore((s) => s.openLogs);
  const closeLogs = useLogDrawerStore((s) => s.closeLogs);
  const logsShown = useLogDrawerStore((s) => s.open && !s.collapsed);
  const { hasNewError, newErrorCount } = useNewLogError(isAdmin);

  const displayName =
    (me?.display_name && me.display_name.trim()) ||
    (me?.email && me.email.trim()) ||
    (meError ? 'Signed out' : '.');

  const { data: briefMeta } = useBriefSignals();
  useNavQueryWarmup();
  const badges = useMemo(() => domainBadgesFromSpine(briefMeta?.spine_badges), [briefMeta?.spine_badges]);
  const attention = briefMeta?.signal_count ?? briefMeta?.spine_badges?.brief ?? 0;

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        setPaletteOpen((p) => !p);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  const handleLogout = useCallback(async () => {
    if (logoutBusy) return;
    setLogoutBusy(true);
    try {
      releaseTenantMoney(qc);
      try {
        await apiPost('/api/v1/auth/logout');
      } catch {
        /* revoke best-effort */
      }
      clearAuthToken();
      await invalidateMe();
      await qc.resetQueries({ queryKey: AUTH_ME_QUERY_KEY });
      router.replace('/login');
    } finally {
      setLogoutBusy(false);
    }
  }, [invalidateMe, logoutBusy, qc, router]);

  const active = activeNavGroup(pathname, searchStr ? `?${searchStr}` : '');
  const contextLabel = active?.label ?? (pathname === '/directory' ? 'What CIP does' : title);
  const mobileDomains = railNavGroups(role).filter((g) => MOBILE_PRIMARY.includes(g.id));

  const rail = (
    <CapabilityRail
      role={role}
      tenantName={briefMeta?.tenant_name}
      tenantStamp={briefMeta?.tenant_period ?? briefMeta?.tenant_stamp}
      displayName={displayName}
      sessionMeta={me ? `${roleLabel(String(me.role))} · session` : undefined}
      badges={badges}
      onNavigate={() => setMobileOpen(false)}
    />
  );

  return (
    // Transparent: the page colour and gradient come from the theme's body (MuiCssBaseline).
    <Box sx={{ display: 'flex', height: '100vh', overflow: 'hidden' }} data-testid="app-shell">
      <Box
        component="nav"
        aria-label="Primary"
        sx={{
          display: { xs: 'none', md: 'block' },
          width: RAIL_WIDTH,
          flexShrink: 0,
          borderRight: '1px solid',
          borderColor: 'divider',
          bgcolor: 'background.elevated',
          height: '100vh',
          overflow: 'hidden',
        }}
      >
        {rail}
      </Box>

      <Drawer
        variant="temporary"
        open={mobileOpen}
        onClose={() => setMobileOpen(false)}
        ModalProps={{ keepMounted: true }}
        sx={{ display: { xs: 'block', md: 'none' } }}
        PaperProps={{ sx: { width: RAIL_WIDTH + 28, boxSizing: 'border-box' } }}
      >
        {rail}
      </Drawer>

      <Box sx={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', height: '100vh', overflow: 'hidden' }}>
        <Box
          component="header"
          data-testid="app-topbar"
          sx={{
            height: 52,
            flexShrink: 0,
            display: 'flex',
            alignItems: 'center',
            gap: 1,
            px: { xs: 1, md: 2.5 },
            borderBottom: '1px solid',
            borderColor: 'divider',
            bgcolor: 'background.elevated',
            zIndex: (t) => t.zIndex.appBar,
          }}
        >
          <IconButton
            color="inherit"
            edge="start"
            aria-label="Open navigation menu"
            onClick={() => setMobileOpen(true)}
            sx={{ display: { md: 'none' } }}
          >
            <MenuIcon />
          </IconButton>
          <Stack direction="row" spacing={1} alignItems="center" sx={{ minWidth: 0, flex: 1 }}>
            <Typography variant="body2" color="text.secondary" noWrap data-testid="topbar-context">
              {contextLabel}
            </Typography>
            {briefMeta?.tenant_period || briefMeta?.tenant_stamp ? (
              <Chip
                size="small"
                variant="outlined"
                label={briefMeta.tenant_period ?? briefMeta.tenant_stamp}
                sx={{ height: 22, display: { xs: 'none', sm: 'inline-flex' } }}
              />
            ) : null}
          </Stack>
          <Tooltip title="Search workflows (Ctrl/? K)">
            <Paper
              component="button"
              type="button"
              onClick={() => setPaletteOpen(true)}
              elevation={0}
              data-testid="topbar-search"
              sx={{
                display: 'flex',
                alignItems: 'center',
                gap: 1,
                height: 34,
                px: 1.25,
                minWidth: { xs: 34, md: 260 },
                cursor: 'pointer',
                color: 'text.secondary',
                bgcolor: 'background.paper',
                boxShadow: 'none',
                font: 'inherit',
                '&:focus-visible': { outline: '2px solid', outlineColor: 'primary.main' },
              }}
              aria-label="Search CIP workflows"
            >
              <SearchIcon fontSize="small" />
              <Typography variant="body2" sx={{ display: { xs: 'none', md: 'block' }, flex: 1, textAlign: 'left' }}>
                Find a workflow.
              </Typography>
              <Typography
                variant="caption"
                sx={{ display: { xs: 'none', md: 'block' }, border: '1px solid', borderColor: 'divider', borderRadius: 0.75, px: 0.5 }}
              >
                ?K
              </Typography>
            </Paper>
          </Tooltip>
          <Tooltip title={attention ? `${attention} signal${attention === 1 ? '' : 's'} need attention` : 'Dashboard'}>
            <IconButton component={Link} href="/brief" aria-label="Dashboard" data-testid="topbar-attention">
              <Badge badgeContent={attention || 0} color="warning" max={99}>
                <NotificationsNoneOutlinedIcon />
              </Badge>
            </IconButton>
          </Tooltip>
          <DiscoveryRunNotice />
          <GlobalBackgroundTasksIndicator />
          {isAdmin ? (
            <Tooltip
              title={
                hasNewError
                  ? `${newErrorCount} new error${newErrorCount === 1 ? '' : 's'} in the logs`
                  : logsShown
                    ? 'Close live logs'
                    : 'Live logs'
              }
            >
              <IconButton
                color="inherit"
                onClick={() => (logsShown ? closeLogs() : openLogs())}
                aria-label={hasNewError ? 'Live logs, new error' : 'Live logs'}
                aria-pressed={logsShown}
                data-testid="topbar-logs"
              >
                <Badge variant="dot" color="error" invisible={!hasNewError} data-testid="topbar-logs-dot">
                  <TerminalIcon />
                </Badge>
              </IconButton>
            </Tooltip>
          ) : null}
          <Tooltip title={density === 'compact' ? 'Comfortable row height' : 'Compact row height'}>
            <IconButton
              color="inherit"
              onClick={() => setDensity(density === 'compact' ? 'comfortable' : 'compact')}
              aria-label="Toggle table density"
            >
              <ViewCompactOutlinedIcon />
            </IconButton>
          </Tooltip>
          <Tooltip title={colorMode === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'}>
            <IconButton
              color="inherit"
              onClick={() => setColorMode(colorMode === 'dark' ? 'light' : 'dark')}
              aria-label={colorMode === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'}
              data-testid="topbar-color-mode"
            >
              {colorMode === 'dark' ? <LightModeOutlinedIcon /> : <DarkModeOutlinedIcon />}
            </IconButton>
          </Tooltip>
          {isAdmin ? (
            <Tooltip title="Settings">
              <IconButton color="inherit" component={Link} href="/settings" aria-label="Settings">
                <SettingsOutlinedIcon />
              </IconButton>
            </Tooltip>
          ) : null}
          {!meError ? (
            <Tooltip title="Sign out">
              <IconButton
                color="inherit"
                onClick={() => void handleLogout()}
                disabled={logoutBusy}
                aria-label="Sign out"
                data-testid="shell-sign-out"
              >
                <LogoutOutlinedIcon fontSize="small" />
              </IconButton>
            </Tooltip>
          ) : null}
        </Box>

        <Box
          component="main"
          data-testid="app-shell-main"
          sx={{ flex: 1, minHeight: 0, overflow: 'auto', pb: { xs: 9, md: 0 } }}
        >
          <MoneyFormatBridge />
          <ObservedTenantConfigNotice />
          <MoneyFormatScope>{children}</MoneyFormatScope>
        </Box>
        {isAdmin ? <LogDock /> : null}
      </Box>

      <Paper
        elevation={0}
        sx={{
          display: { xs: 'block', md: 'none' },
          position: 'fixed',
          bottom: 0,
          left: 0,
          right: 0,
          borderRadius: 0,
          borderTop: '1px solid',
          borderColor: 'divider',
          zIndex: (t) => t.zIndex.appBar,
          boxShadow: 'none',
        }}
        data-testid="mobile-bottom-nav"
      >
        <BottomNavigation showLabels value={active?.id ?? 'more'} sx={{ height: 60, bgcolor: 'background.default' }}>
          {mobileDomains.map((d) => {
            const Icon = DOMAIN_ICONS[d.id] ?? MoreHorizIcon;
            return (
            <BottomNavigationAction
              key={d.id}
              value={d.id}
              label={d.short ?? d.label}
              icon={<Icon />}
              component={Link}
              href={d.href ?? d.items[0].href}
              sx={{ minWidth: 0, '& .MuiBottomNavigationAction-label': { fontSize: 11 } }}
            />
            );
          })}
          <BottomNavigationAction
            value="more"
            label="More"
            icon={<MoreHorizIcon />}
            onClick={() => setMobileOpen(true)}
            sx={{ minWidth: 0, '& .MuiBottomNavigationAction-label': { fontSize: 11 } }}
          />
        </BottomNavigation>
      </Paper>

      <CommandPalette open={paletteOpen} onClose={() => setPaletteOpen(false)} role={role} />
    </Box>
  );
}
