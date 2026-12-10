import { Link, useLocation, useNavigate, type RouteObject } from 'react-router-dom';
import {
  Home,
  Bot,
  Blocks,
  Brain,
  Database,
  FolderOpen,
  ServerCog,
  Wrench,
  MessageSquarePlus,
  Workflow,
  ListTodo,
  Radio,
  ChevronLeft,
  ChevronRight,
  ExternalLink,
  Layers,
  ShieldCheck,
  ScanSearch,
  Sparkles,
  type LucideIcon,
} from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState, lazy, Suspense } from 'react';
import type { ComponentType, CSSProperties } from 'react';
import { createPortal } from 'react-dom';
import { useTranslation } from 'react-i18next';
import { onboardingAPI } from '@/api/onboarding';

const SIDEBAR_COLLAPSED_KEY = 'flocks_layout_sidebar_collapsed';

type LazyLayoutModule = { default: ComponentType<any> };

function lazyLayoutComponent<T extends LazyLayoutModule>(
  loader: () => Promise<T>,
  namespaces: readonly string[] = [],
) {
  return lazy(() => recoverLazyLoad(
    Promise.all([loader(), preloadI18nNamespaces(namespaces)]).then(([module]) => module),
  ));
}

// Tailwind's lg: from here the sidebar is beside the page, below it a drawer.
const WIDE_SCREEN_QUERY = '(min-width: 1024px)';

/** Whether the screen is wide enough for the sidebar beside the page (an environment without media queries counts as wide). */
function useWideScreen(): boolean {
  const [wide, setWide] = useState(() => (typeof window.matchMedia === 'function' ? window.matchMedia(WIDE_SCREEN_QUERY).matches : true));
  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return undefined;
    const query = window.matchMedia(WIDE_SCREEN_QUERY);
    const update = () => setWide(query.matches);
    update();
    query.addEventListener('change', update);
    return () => query.removeEventListener('change', update);
  }, []);
  return wide;
}

function readSidebarCollapsed(): boolean {
  try {
    return localStorage.getItem(SIDEBAR_COLLAPSED_KEY) === 'true';
  } catch {
    return false;
  }
}

const OnboardingModal = lazyLayoutComponent(() => import('@/components/common/OnboardingModal'));
const UpdateModal = lazyLayoutComponent(() => import('@/components/common/UpdateModal'), ['update']);
const NotificationModal = lazyLayoutComponent(() => import('@/components/common/NotificationModal'), ['notification']);
import { DEFAULT_UPDATE_CHANNEL, checkUpdate, getCurrentRelease, noteOlderBackend, type VersionInfo } from '@/api/update';
import { enterpriseUpgradeApi, enterpriseVersionInfo } from '@/api/enterpriseUpgrade';
import { isServiceRefusal } from '@/utils/error';
import { withReleaseUpdate } from '@/utils/releaseUpdate';
import type { EnterpriseUpdate } from '@/components/common/UpdateModal';
import {
  ackNotification,
  getActiveNotifications,
  getNotificationAckStatus,
  type UserNotification,
} from '@/api/notifications';
import registry, { type ExtensionNavItem } from '@ext/registry';
import { useAuth } from '@/contexts/AuthContext';
import { useProductName } from '@/contexts/ProductNameContext';
import { formatProductVersion } from '@/utils/productVersion';
import { useConfirm } from '@/components/common/ConfirmDialog';
import { BackendStatusBanner } from '@/components/common/BackendStatusBanner';
import { InstallationResultBanner } from '@/components/common/InstallationResultBanner';
import { getLocalizedReleaseNotes } from '@/utils/releaseNotes';
import { UPDATE_DISMISSED_KEY, buildUpdateDismissalKey, isUpdateDismissed } from '@/utils/updateDismissal';
import { useWebUIContractPages } from '@/hooks/useWebUIContractPages';
import { useSceneSuiteUpdates } from '@/hooks/useSceneSuiteUpdates';
import { sceneCategories } from '@/pages/SceneSuites/model';
import { openSceneForUse } from '@/pages/SceneSuites/useScene';
import { useTaskDashboard } from '@/hooks/useTasks';
import { usePluginAccessStatus } from '@/hooks/usePluginAccessStatus';
import { preloadI18nNamespaces } from '@/i18nResources';
import { resolveWebUIContractPageIcon } from '@/utils/webuiContractPageIcons';
import {
  buildWebUIContractWorkspacePageList,
  buildWebUIContractWorkspaceSections,
  getLocalizedWebUIContractTitle,
  workspaceSectionHref,
} from '@/utils/webuiContractWorkspaceSections';
import { useWorkspacePageOrders } from '@/hooks/useWorkspacePageOrders';
import { useLayoutOpenTabs } from '@/hooks/useLayoutOpenTabs';
import { useSidebarResize } from '@/hooks/useSidebarResize';
import { findActiveTabHref, resolveOpenTabs } from '@/utils/layoutTabs';
import { standaloneSceneHref, standaloneSceneOfTab } from '@/utils/standaloneScene';
import {
  AGENT_WORKSPACE,
  AGENT_WORKSHOP,
  AGENT_WORKSHOP_DEFAULT_PATH,
  AGENT_WORKSPACE_DEFAULT_PATH,
  CODE_AUDIT_WORKSPACE_ID,
  SCENE_MANAGEMENT,
  SCENE_SUITES_PATH,
  isOpenSceneWorkspace,
  isSceneSuitesPath,
  openTabsOnLoad,
  readCurrentWorkspace,
  readWorkspacePaths,
  resolveNavRoute,
  saveCurrentWorkspace,
  saveWorkspacePaths,
  sceneNavWorkspace,
  sceneWorkspaceIdOf,
  workspaceIdFromPath,
  workspacePathsOnLoad,
  type NavWorkspaceId,
  type NavWorkspacePaths,
} from '@/utils/navPartitions';
import WorkspaceHeader, { type HeaderWorkspace } from './WorkspaceHeader';
import ScenePinMenu from './ScenePinMenu';
import AccountMenu, { AccountMenuDialog, type AccountMenuExtraItem } from './AccountMenu';
import { useSettingsSectionGroups } from '@/utils/settingsSections';
import SessionHistoryPanel from './SessionHistoryPanel';
import SidebarHistorySplit from './SidebarHistorySplit';
import KeepAlivePanes from './KeepAlivePanes';
import { LayoutAccountSlotContext } from './LayoutAccountSlot';
import { contentRoutes as appContentRoutes } from '@/routes/contentRoutes';
import LazyLoadErrorBoundary from '@/components/common/LazyLoadErrorBoundary';
import type { WebUIContractWorkspaceListItem } from '@/api/webuiContractPages';
import { recoverLazyLoad } from '@/utils/chunkLoadRecovery';

const UPDATE_CHECK_INTERVAL_MS = 3_600_000;
const UPDATE_CHECK_MIN_GAP_MS = 600_000;
const UPDATE_CHECK_INITIAL_DELAY_MS = 250;
// Pane used for routes that are not a nav entry (settings, for one).
const TRANSIENT_PANE_HREF = '__current__';
// A scene in the scene management menu starts where the name of its category does (after the header's arrow).
const PLAIN_NAV_ITEM_CLASS = 'pl-8';
// The button that opens a scene in a browser tab of its own, always shown at the end of the scene's entry,
// which keeps the room for it. Whether a scene is pinned is not marked here: the pin menu of the top
// navigation shows and changes that.
const STANDALONE_ROOM_CLASS = 'pr-9';
const STANDALONE_BUTTON_CLASS = 'absolute right-1.5 top-1/2 grid h-6 w-6 -translate-y-1/2 place-items-center rounded text-ui-secondary transition-colors hover:bg-black/10 hover:text-ui-text focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ui-focus dark:hover:bg-white/[0.12]';

interface NavItem {
  name: string;
  href: string;
  icon: LucideIcon;
  pageId?: string;
  /** Starts a new chat, or a Rex session referencing a scene, instead of routing to a stored path. */
  action?: 'new-chat' | 'scene-use';
  /** For scene-use: the scene suite to reference. */
  suiteId?: string;
  count?: number;
  accent?: boolean;
  /** A short state next to the name (a scene's 待配置). */
  status?: string;
  /** A page of the scene above it in the scene management menu. */
  indent?: boolean;
  /** A scene in the scene management menu: its name alone under its category; its icon stands for it only in the folded sidebar. */
  plain?: boolean;
  /** A scene of the scene management menu that has a workspace: the address that opens it in a browser tab of its own. */
  standaloneHref?: string;
}

interface NavSection {
  id: string;
  name?: string;
  items: NavItem[];
  collapsible?: boolean;
  /** How many scenes a category of the scene management menu lists, shown at the end of its header. */
  count?: number;
}

interface LayoutProps {
  contentRoutes?: RouteObject[];
}

// Versions on screen are written one way: v<year>.<month>.<day>.<build> (utils/productVersion).
const formatUpdateVersion = formatProductVersion;

function currentProductVersion(info: VersionInfo): string | null {
  return info.current_version || null;
}

function latestProductVersion(info: VersionInfo): string | null {
  return info.latest_version || null;
}

/** A bundle version written as `v<number>` (installers may record it as `<edition>-v<number>`). */
function formatBundleVersion(version?: string | null): string | null {
  const normalized = (version || '').trim().replace(/^[a-z]+-v(?=\d)/i, '').replace(/^v/i, '');
  return normalized ? `v${normalized}` : null;
}

function buildUpdateNotification(
  info: VersionInfo | null,
  language: string,
  productName: string,
): UserNotification | null {
  const releaseNotes = getLocalizedReleaseNotes(info?.release_notes, language);
  if (!info || info.error || !releaseNotes) return null;
  const isZh = language.toLowerCase().startsWith('zh');
  const summary = isZh ? '这里是本次版本值得关注的新功能和变化。' : 'Here are the highlights from this version.';
  if (info.channel && info.channel !== 'flocks' && info.channel !== DEFAULT_UPDATE_CHANNEL) {
    // A release an update channel installed announces itself, under the name the install shows.
    const bundleVersion = formatBundleVersion(info.current_bundle_version || info.latest_version || info.current_version);
    if (!bundleVersion) return null;
    // Own prefix: a bundle may share its number with a Core release. Core and component versions
    // are part of the key: a component-only update keeps the bundle number.
    const coreVersion = formatBundleVersion(info.current_core_version);
    const componentVersion = formatBundleVersion(info.current_component_version);
    const releaseKey = [
      bundleVersion,
      coreVersion && `core-${coreVersion}`,
      componentVersion && `component-${componentVersion}`,
    ].filter(Boolean).join('-');
    return {
      id: `whats-new-${info.channel}-${releaseKey}`,
      kind: 'whats_new',
      title: isZh
        ? `${productName} ${formatProductVersion(bundleVersion)} 更新内容`
        : `What's new in ${productName} ${formatProductVersion(bundleVersion)}`,
      summary,
      body: releaseNotes,
      highlights: [],
      version: bundleVersion,
      priority: 20,
    };
  }
  const version = info.latest_version ?? info.current_version;
  if (!version || version === 'unknown') return null;
  return {
    id: `whats-new-${version}`,
    kind: 'whats_new',
    title: isZh ? `Flocks ${formatUpdateVersion(version)} 更新内容` : `What's new in Flocks ${formatUpdateVersion(version)}`,
    summary,
    body: releaseNotes,
    highlights: [],
    version,
    priority: 20,
  };
}

/**
 * The path an entry or a module reopens at. The scene manager's address names
 * the scene its drawer shows: it is not kept, so a scene (another account's
 * private one, say) is never reopened by name for whoever signs in next.
 */
function rememberedPath(pathname: string, search: string): string {
  return isSceneSuitesPath(pathname) ? pathname : `${pathname}${search}`;
}

/** Scene workspaces the switcher offers, in the order the API returns them. */
function sceneHeaderIcon(workspace: WebUIContractWorkspaceListItem): LucideIcon {
  const id = workspace.id.toLowerCase();
  if (id.includes('soc')) return ShieldCheck;
  if (id.includes('code') || id.includes('audit') || id.includes('security')) return ScanSearch;
  return Layers;
}

export default function Layout({ contentRoutes = appContentRoutes }: LayoutProps = {}) {
  const location = useLocation();
  const navigate = useNavigate();
  const { user, logout } = useAuth();
  const confirm = useConfirm();
  const { t, i18n } = useTranslation('nav');
  const { t: tAuth } = useTranslation('auth');
  const { productName, logoUrl, setPageTitle } = useProductName();
  // Plugin access requests waiting for this user, asked again every minute for the bell.
  const pluginAccess = usePluginAccessStatus(60_000);
  // A browser tab opened for one scene shows that scene on its own (utils/standaloneScene).
  const [standaloneSceneId] = useState(standaloneSceneOfTab);

  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [collapsed, setCollapsed] = useState(readSidebarCollapsed);
  const sidebarResize = useSidebarResize(!collapsed);
  const isHome = location.pathname === '/';
  const [showOnboarding, setShowOnboarding] = useState(false);
  const onboardingCheckGeneration = useRef(0);
  // Onboarding writes model credentials and the default model, so only admins get it
  // (and a session that drops to member does not keep the dialog).
  const canOnboard = user?.role === 'admin';
  const [updateState, setUpdateState] = useState<'idle' | 'pending' | 'visible'>('idle');
  const [enterpriseUpdate, setEnterpriseUpdate] = useState<EnterpriseUpdate | null>(null);
  // Whether this machine has an enterprise licence is known once asked; a build with its own update
  // channel never asks.
  const [enterpriseRead, setEnterpriseRead] = useState(Boolean(registry.updateChannel));
  const [hasCompletedUpdateCheck, setHasCompletedUpdateCheck] = useState(false);
  // Once on screen the guide stays there (it holds what the person is typing); asked for by hand, it opens.
  const [onboardingPresented, setOnboardingPresented] = useState(false);
  // On a machine with a licence the move to the new enterprise edition comes first: a guide to a
  // model nobody has set up yet would hide it. The guide opens when the check has nothing to offer,
  // or when its dialog is closed.
  const onboardingWaits = !onboardingPresented && !registry.updateChannel
    && (!enterpriseRead || (enterpriseUpdate !== null && (!hasCompletedUpdateCheck || updateState !== 'idle')));
  const onboardingOpen = showOnboarding && canOnboard && !onboardingWaits;
  // Whether the open dialog was asked for explicitly. Inferring it from
  // "we have no cached version info" was fragile: a background refresh landing
  // while the dialog was open filled the cache and silently turned the forced
  // check off under it.
  const [updateCheckForced, setUpdateCheckForced] = useState(false);
  const handleUpdatePresented = useCallback(() => {
    if (document.visibilityState === 'visible') setUpdateState('visible');
  }, []);
  const requestUpdate = useCallback(() => {
    setUpdateState((state) => (state === 'visible' ? state : 'pending'));
  }, []);
  const closeUpdate = useCallback(() => {
    setUpdateState('idle');
    setUpdateCheckForced(false);
  }, []);

  const [hasUpdate, setHasUpdate] = useState(false);
  const [latestVersion, setLatestVersion] = useState<string | null>(null);
  const [currentVersion, setCurrentVersion] = useState<string | null>(null);
  const [updateInfo, setUpdateInfo] = useState<VersionInfo | null>(null);
  const [currentRelease, setCurrentRelease] = useState<{ userId: string; info: VersionInfo | null } | null>(null);
  const lastUpdateCheckAtRef = useRef(0);
  const checkingUpdateRef = useRef(false);
  const lastPromptedVersionRef = useRef<string | null>(null);
  const [notifications, setNotifications] = useState<UserNotification[]>([]);
  const [updateNotification, setUpdateNotification] = useState<UserNotification | null>(null);
  const [backendNotificationsReady, setBackendNotificationsReady] = useState(false);
  const [updateNotificationReady, setUpdateNotificationReady] = useState(false);
  const [acknowledgingNotificationIds, setAcknowledgingNotificationIds] = useState<string[]>([]);
  const lastNotificationFetchKeyRef = useRef<string | null>(null);
  const canManageUpdates = user?.role === 'admin';
  const notificationGateReady = !canManageUpdates || hasCompletedUpdateCheck;
  const currentReleaseReady = !!user?.id && currentRelease?.userId === user.id;

  const {
    pages: webuiContractPages,
    workspaces: webuiContractWorkspaces = [],
    loading: webuiContractNavLoading,
    error: webuiContractNavError,
  } = useWebUIContractPages();
  const viewingScenes = location.pathname === '/scenes' || location.pathname.startsWith('/scenes/');
  // The scene manager shows every scene on a card, with the button that opens it in a browser tab of
  // its own: its page folds the sidebar, which lists nothing a card shows. The fold is the page's own:
  // the one the user chose (`collapsed`, kept by the browser) stays as it was for every other page.
  const folded = collapsed || viewingScenes;
  // Where the scene manager's page puts the account menu (LayoutAccountSlot).
  const [accountSlot, setAccountSlot] = useState<HTMLElement | null>(null);
  const wideScreen = useWideScreen();
  // A dialog opened from the account menu stays with the layout: the menu moves between places, the dialog stays open.
  const [accountDialog, setAccountDialog] = useState<AccountMenuExtraItem | null>(null);
  const {
    hasUnseenSuites,
    suites: sceneSuites = [],
    loading: sceneSuitesLoading,
    error: sceneSuitesError,
  } = useSceneSuiteUpdates({ viewingScenes, userId: user?.id });
  const workspacePageOrders = useWorkspacePageOrders();
  const { counts: taskCounts } = useTaskDashboard();
  const [openTabRecords, setOpenTabRecords] = useLayoutOpenTabs(openTabsOnLoad);
  const openTabRecordsRef = useRef(openTabRecords);
  useEffect(() => {
    openTabRecordsRef.current = openTabRecords;
  }, [openTabRecords]);
  const [collapsedNavSectionIds, setCollapsedNavSectionIds] = useState<Set<string>>(new Set());

  // Entries an extension registered, admin-only ones dropped for members, in
  // registry order. Empty in a stock build.
  const extensionNavItems = useMemo(() => {
    const label = (item: ExtensionNavItem) => {
      const ns = item.ns || 'nav';
      return i18n.exists?.(item.labelKey, { ns }) === false
        ? item.labelKey
        : t(item.labelKey, { ns, productName });
    };
    const toItem = (item: ExtensionNavItem): AccountMenuExtraItem => ({
      id: item.id,
      name: label(item),
      href: item.href,
      icon: item.icon,
      highlight: item.highlight,
      badge: item.badge,
      badgeTone: item.badgeTone,
      dialog: item.dialog,
    });
    const visible = registry.navItems
      .filter((item) => !item.adminOnly || user?.role === 'admin')
      .sort((a, b) => (a.order ?? 0) - (b.order ?? 0));
    return {
      accountMenu: visible.filter((item) => item.placement === 'accountMenu').map(toItem),
      // Sidebar entries join the Agent workshop's tools and models group.
      workshop: visible.filter((item) => (item.placement ?? 'sidebar') === 'sidebar').map(toItem),
    };
  }, [i18n, productName, t, user?.role]);

  const toggleCollapsed = useCallback(() => {
    setCollapsed((value) => {
      const next = !value;
      try {
        localStorage.setItem(SIDEBAR_COLLAPSED_KEY, String(next));
      } catch {
        // Collapse memory is a convenience only.
      }
      return next;
    });
  }, []);

  useEffect(() => {
    if (!isHome || !canOnboard) return undefined;
    let cancelled = false;
    const generation = ++onboardingCheckGeneration.current;
    onboardingAPI.getStatus()
      .then((res) => {
        if (!cancelled && generation === onboardingCheckGeneration.current
          && !res.data.completed && !res.data.dismissed) setShowOnboarding(true);
      })
      .catch(() => {
        // Only open automatically when the server confirms setup is needed.
        // An unavailable status must not bypass a saved dismissal preference.
      });
    return () => {
      cancelled = true;
    };
  }, [isHome, canOnboard, user?.id]);

  const handleOpenOnboarding = useCallback(() => {
    if (canOnboard) {
      onboardingCheckGeneration.current += 1;
      setOnboardingPresented(true);
      setShowOnboarding(true);
    }
  }, [canOnboard]);

  useEffect(() => {
    if (onboardingOpen) setOnboardingPresented(true);
  }, [onboardingOpen]);

  const handleCloseOnboarding = useCallback(() => {
    onboardingCheckGeneration.current += 1;
    setShowOnboarding(false);
  }, []);

  useEffect(() => {
    window.addEventListener('flocks:open-onboarding', handleOpenOnboarding);
    return () => window.removeEventListener('flocks:open-onboarding', handleOpenOnboarding);
  }, [handleOpenOnboarding]);

  // A machine with an enterprise licence still good (the old enterprise edition after the page
  // brought it to this open edition, or a licence taken here) is updated to the new enterprise
  // edition, from Console, as the old edition's own reminder did. One whose licence has lapsed
  // (expired, revoked, replaced: the server's judgement), or with none, is the open edition's and
  // checks the open edition's releases. A release's own channel, when there is one, has the machine
  // already.
  const enterpriseUpdateRef = useRef<EnterpriseUpdate | null>(null);
  const findEnterpriseUpdate = useCallback(async () => {
    if (registry.updateChannel) return null;
    const situation = await enterpriseUpgradeApi.situation().catch((err) => {
      // Its own 404 for the question: on some proxies a service that is restarting is a 404 too.
      if (err?.response?.status === 404 && isServiceRefusal(err)) noteOlderBackend();
      return undefined;
    });
    setEnterpriseRead(true);
    // Not answering just now says nothing about the machine: what was known stands.
    if (situation === undefined) return enterpriseUpdateRef.current;
    const found = situation.available && situation.previous?.license_id && !situation.previous.lapsed
      ? { installRoot: situation.install_root, canStart: situation.can_start }
      : null;
    const known = enterpriseUpdateRef.current;
    if (!(known && found && known.installRoot === found.installRoot && known.canStart === found.canStart)) {
      // What the other side offered (a licence lapsed, or taken, since) is not handed on: the dialog
      // opened in its place checks again, or takes what this check finds.
      if (Boolean(known) !== Boolean(found)) setUpdateInfo(null);
      enterpriseUpdateRef.current = found;
      setEnterpriseUpdate(found);
    }
    return enterpriseUpdateRef.current;
  }, []);

  const refreshUpdateStatus = useCallback(async (bypassMinGap = false) => {
    if (!canManageUpdates) return;

    const now = Date.now();
    if (checkingUpdateRef.current) return;
    if (!bypassMinGap && now - lastUpdateCheckAtRef.current < UPDATE_CHECK_MIN_GAP_MS) return;

    checkingUpdateRef.current = true;
    lastUpdateCheckAtRef.current = now;

    try {
      const info = await findEnterpriseUpdate()
        ? await enterpriseVersionInfo()
        : await withReleaseUpdate(await checkUpdate(i18n.language, registry.updateChannel), registry.releaseUpdate);
      setUpdateInfo(info);

      const displayCurrentVersion = currentProductVersion(info);
      const displayLatestVersion = latestProductVersion(info);

      if (displayCurrentVersion) {
        setCurrentVersion(displayCurrentVersion);
      }

      if (info.has_update && displayLatestVersion) {
        setHasUpdate(true);
        setLatestVersion(displayLatestVersion);
        const updateDismissalKey = buildUpdateDismissalKey(info);

        if (
          canManageUpdates
          && updateDismissalKey
          && lastPromptedVersionRef.current !== updateDismissalKey
          && !isUpdateDismissed(info, localStorage.getItem(UPDATE_DISMISSED_KEY))
        ) {
          lastPromptedVersionRef.current = updateDismissalKey;
          requestUpdate();
        }
        return;
      }

      if (!info.error) {
        setHasUpdate(false);
        setLatestVersion(displayLatestVersion);
      }
    } catch {
      // Keep the last known update state on transient failures.
    } finally {
      checkingUpdateRef.current = false;
      setHasCompletedUpdateCheck(true);
    }
  }, [canManageUpdates, findEnterpriseUpdate, i18n.language, requestUpdate]);

  useEffect(() => {
    if (!canManageUpdates) return undefined;

    const initialCheckTimerId = window.setTimeout(() => {
      refreshUpdateStatus(true);
    }, UPDATE_CHECK_INITIAL_DELAY_MS);

    const intervalId = window.setInterval(() => {
      if (document.visibilityState === 'visible') {
        refreshUpdateStatus();
      }
    }, UPDATE_CHECK_INTERVAL_MS);

    const handleVisibilityChange = () => {
      if (document.visibilityState === 'visible') {
        refreshUpdateStatus();
      }
    };

    const handleWindowFocus = () => {
      refreshUpdateStatus();
    };

    document.addEventListener('visibilitychange', handleVisibilityChange);
    window.addEventListener('focus', handleWindowFocus);

    return () => {
      window.clearTimeout(initialCheckTimerId);
      window.clearInterval(intervalId);
      document.removeEventListener('visibilitychange', handleVisibilityChange);
      window.removeEventListener('focus', handleWindowFocus);
    };
  }, [canManageUpdates, refreshUpdateStatus]);

  useEffect(() => {
    if (!user?.id) {
      setNotifications([]);
      setUpdateNotification(null);
      setBackendNotificationsReady(false);
      setUpdateNotificationReady(false);
      setAcknowledgingNotificationIds([]);
      lastNotificationFetchKeyRef.current = null;
      return;
    }
    const fetchKey = `${user.id}:${i18n.language}`;
    if (lastNotificationFetchKeyRef.current === fetchKey) return;
    const previousFetchKey = lastNotificationFetchKeyRef.current;
    lastNotificationFetchKeyRef.current = fetchKey;
    setBackendNotificationsReady(false);

    let cancelled = false;
    void getActiveNotifications(i18n.language)
      .then((items) => {
        if (cancelled) return;
        setNotifications((prev) => {
          const byId = new Map(prev.map((item) => [item.id, item]));
          for (const item of items) {
            byId.set(item.id, item);
          }
          return Array.from(byId.values()).sort((a, b) => a.priority - b.priority);
        });
        setBackendNotificationsReady(true);
      })
      .catch(() => {
        // Notification failures should never block the main product surface.
        if (lastNotificationFetchKeyRef.current === fetchKey) {
          lastNotificationFetchKeyRef.current = previousFetchKey;
        }
        if (!cancelled) {
          setBackendNotificationsReady(true);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [i18n.language, user?.id]);

  useEffect(() => {
    const userId = user?.id;
    if (!userId) {
      setCurrentRelease(null);
      return;
    }

    let cancelled = false;
    void getCurrentRelease()
      .then((info) => {
        if (!cancelled) setCurrentRelease({ userId, info });
      })
      .catch(() => {
        if (!cancelled) setCurrentRelease({ userId, info: null });
      });

    return () => {
      cancelled = true;
    };
  }, [user?.id]);

  useEffect(() => {
    if (!user?.id) {
      setUpdateNotification(null);
      setUpdateNotificationReady(false);
      return;
    }
    if (!notificationGateReady || !currentReleaseReady) return;

    setUpdateNotificationReady(false);
    const notification = buildUpdateNotification(currentRelease?.info ?? null, i18n.language, productName);
    if (!notification) {
      setUpdateNotification(null);
      setUpdateNotificationReady(true);
      return;
    }

    let cancelled = false;
    void getNotificationAckStatus(notification.id)
      .then((status) => {
        if (cancelled) return;
        setUpdateNotification(status.acknowledged ? null : notification);
        setUpdateNotificationReady(true);
      })
      .catch(() => {
        if (cancelled) return;
        setUpdateNotification(notification);
        setUpdateNotificationReady(true);
      });

    return () => {
      cancelled = true;
    };
  }, [currentRelease, currentReleaseReady, i18n.language, notificationGateReady, productName, user?.id]);

  const allNotifications = updateNotification
    ? [...notifications, updateNotification].sort((a, b) => a.priority - b.priority)
    : notifications;
  const visibleNotifications = backendNotificationsReady && currentReleaseReady && updateNotificationReady && !onboardingOpen && updateState === 'idle' && allNotifications.length > 0
    ? allNotifications
    : [];

  const removeNotifications = useCallback((items: UserNotification[]) => {
    const visibleIds = new Set(items.map((item) => item.id));
    setNotifications((prev) => prev.filter((item) => !visibleIds.has(item.id)));
    setUpdateNotification((prev) => (prev && visibleIds.has(prev.id) ? null : prev));
  }, []);

  const closeVisibleNotification = useCallback((notification?: UserNotification) => {
    if (visibleNotifications.length === 0 || acknowledgingNotificationIds.length > 0) return;
    removeNotifications(notification ? [notification] : visibleNotifications);
  }, [acknowledgingNotificationIds.length, removeNotifications, visibleNotifications]);

  const dismissVisibleNotificationForever = useCallback(async () => {
    if (acknowledgingNotificationIds.length > 0) return;
    if (visibleNotifications.length === 0) return;
    setAcknowledgingNotificationIds(visibleNotifications.map((item) => item.id));
    try {
      await Promise.all(visibleNotifications.map((item) => ackNotification(item.id)));
    } catch {
      // Keep the UI moving; the server will retry visibility on the next login if dismiss failed.
    } finally {
      removeNotifications(visibleNotifications);
      setAcknowledgingNotificationIds([]);
    }
  }, [acknowledgingNotificationIds.length, removeNotifications, visibleNotifications]);

  // ── Workspaces ────────────────────────────────────────────────────────────
  const sceneWorkspaces = useMemo(
    () => webuiContractWorkspaces.filter((workspace) => workspace.placement === 'sceneWorkspace'),
    [webuiContractWorkspaces],
  );
  const openSceneWorkspaces = useMemo(
    () => sceneWorkspaces.filter(isOpenSceneWorkspace),
    [sceneWorkspaces],
  );
  // The scenes the user pinned have a tab of their own, in the order pinned, while
  // they can open (installed, switched on, unlocked); scene management lists them all.
  const pinnedSceneWorkspaces = useMemo(() => sceneSuites
    .filter((suite) => typeof suite.pinOrder === 'number' && suite.workspaceId)
    .sort((left, right) => (left.pinOrder ?? 0) - (right.pinOrder ?? 0))
    .map((suite) => openSceneWorkspaces.find((workspace) => workspace.id === suite.workspaceId))
    .filter((workspace, index, list): workspace is WebUIContractWorkspaceListItem => (
      // Two suites can ship the same workspace: one tab.
      Boolean(workspace) && list.findIndex((other) => other?.id === workspace?.id) === index
    )),
  [openSceneWorkspaces, sceneSuites]);
  const tabbedSceneIds = useMemo(
    () => new Set(pinnedSceneWorkspaces.map((workspace) => workspace.id)),
    [pinnedSceneWorkspaces],
  );
  // The scenes shown with a sidebar of their own: the pinned ones, and the one this browser tab was opened for.
  const moduleSceneIds = useMemo(
    () => (standaloneSceneId && !tabbedSceneIds.has(standaloneSceneId)
      ? new Set([...tabbedSceneIds, standaloneSceneId])
      : tabbedSceneIds),
    [standaloneSceneId, tabbedSceneIds],
  );
  const headerWorkspaces = useMemo<HeaderWorkspace[]>(() => [
    // WorkspaceModuleNav adds scene management last and applies the browser's custom header order.
    { id: AGENT_WORKSPACE, name: t('workbench'), icon: Home },
    { id: AGENT_WORKSHOP, name: t('agentWorkshop'), icon: Bot, separated: true },
    ...pinnedSceneWorkspaces.map((workspace, index) => ({
      id: sceneNavWorkspace(workspace.id),
      name: getLocalizedWebUIContractTitle(workspace, i18n.language),
      icon: sceneHeaderIcon(workspace),
      separated: index === 0,
    })),
  ], [i18n.language, pinnedSceneWorkspaces, t]);

  // Which scenes are pinned comes with the scene list: until it is read, a scene
  // page cannot be placed (under its own tab or under scene management).
  const navStateReady = (!webuiContractNavLoading
    || webuiContractWorkspaces.length > 0
    || webuiContractPages.length > 0)
    && (!sceneSuitesLoading || sceneSuites.length > 0 || Boolean(sceneSuitesError));

  // Last path visited inside each workspace, so switching back lands there.
  // Extension pages listed in the workshop's menu belong to the workshop.
  // What earlier loads stored is read once; code audit starts over (workspacePathsOnLoad).
  const workshopPaths = useMemo(() => extensionNavItems.workshop.map((item) => item.href), [extensionNavItems]);
  const [workspacePathsOnMount] = useState(() => workspacePathsOnLoad(readWorkspacePaths(workshopPaths)));
  const workspacePathsRef = useRef<NavWorkspacePaths>(workspacePathsOnMount);
  // Validate remembered paths against the workspace's current placement.
  const pathNavigation = useCallback((path: string | undefined): NavWorkspaceId | null => {
    if (!path) return null;
    const route = resolveNavRoute(path, webuiContractWorkspaces, workshopPaths, moduleSceneIds);
    return route.kind === 'workspace' ? route.workspace : null;
  }, [moduleSceneIds, webuiContractWorkspaces, workshopPaths]);

  // Remember the module to return to when leaving settings.
  const routeNav = resolveNavRoute(
    `${location.pathname}${location.search}`,
    navStateReady ? webuiContractWorkspaces : null,
    workshopPaths,
    navStateReady ? moduleSceneIds : null,
  );
  const [rememberedWorkspace, setRememberedWorkspace] = useState<NavWorkspaceId>(readCurrentWorkspace);
  const routeWorkspace = routeNav.kind === 'workspace' ? routeNav.workspace : null;
  const inHeader = (workspaceId: NavWorkspaceId | null) => workspaceId === SCENE_MANAGEMENT
    || headerWorkspaces.some((workspace) => workspace.id === workspaceId);
  const currentWorkspace = routeWorkspace ?? (inHeader(rememberedWorkspace) ? rememberedWorkspace : AGENT_WORKSPACE);
  // On its own: the scene this browser tab was opened for is on screen. Its sidebar is all the
  // navigation there is; the module tabs come back on any page outside the scene.
  const standalone = standaloneSceneId !== null && routeWorkspace === sceneNavWorkspace(standaloneSceneId);
  const standaloneWorkspace = standalone
    ? openSceneWorkspaces.find((workspace) => workspace.id === standaloneSceneId)
    : undefined;
  // With the tabs gone, the browser tab's title is what names the scene.
  const standaloneTitle = standaloneWorkspace ? getLocalizedWebUIContractTitle(standaloneWorkspace, i18n.language) : null;
  useEffect(() => {
    setPageTitle(standaloneTitle);
    return () => setPageTitle(null);
  }, [setPageTitle, standaloneTitle]);
  useEffect(() => {
    if (!routeWorkspace || !navStateReady) return;
    // Only remember scene modules that are open.
    const sceneId = sceneWorkspaceIdOf(routeWorkspace);
    if (sceneId && !openSceneWorkspaces.some((workspace) => workspace.id === sceneId)) return;
    setRememberedWorkspace(routeWorkspace);
    saveCurrentWorkspace(routeWorkspace);
  }, [navStateReady, openSceneWorkspaces, routeWorkspace]);

  useEffect(() => {
    if (!routeWorkspace || !navStateReady) return;
    const path = rememberedPath(location.pathname, location.search);
    const next = { ...workspacePathsRef.current, [routeWorkspace]: path };
    workspacePathsRef.current = next;
    saveWorkspacePaths(next);
  }, [location.pathname, location.search, navStateReady, routeWorkspace]);

  const newChat = useCallback(() => {
    setSidebarOpen(false);
    navigate('/sessions', { state: { skipLastSelectedSessionRestore: true } });
  }, [navigate]);

  // ── Sidebar sections for the current workspace ───────────────────────────
  const workbenchSection = useMemo<NavSection>(() => {
    const workbenchItems: NavItem[] = webuiContractWorkspaces
      .filter((workspace) => workspace.placement === 'aiWorkbench' && workspace.enabled && !workspace.locked)
      .flatMap((workspace) => workspacePageOrders
        .apply(workspace.id, buildWebUIContractWorkspacePageList(workspace, i18n.language)
          .filter((page) => page.enabled && page.buildStatus === 'ready'))
        .map((page) => ({
          pageId: page.id,
          name: page.title,
          href: `${workspace.route}/${page.id}`,
          icon: resolveWebUIContractPageIcon(page.icon),
        })));
    const customItems: NavItem[] = webuiContractPages
      .filter((page) => !page.workspaceId && page.enabled && page.placement === 'home.after' && page.buildStatus === 'ready')
      .map((page) => ({
        name: getLocalizedWebUIContractTitle(page, i18n.language),
        href: page.route,
        icon: resolveWebUIContractPageIcon(page.icon),
      }));
    return {
      id: 'agent',
      items: [
        { name: t('flocksHome'), href: '/', icon: Home },
        { name: t('newChat'), href: '/sessions', icon: MessageSquarePlus, action: 'new-chat', accent: true },
        { name: t('tasks'), href: '/tasks', icon: ListTodo, count: taskCounts ? (taskCounts.running ?? 0) + (taskCounts.queued ?? 0) : undefined },
        { name: t('workspace'), href: '/workspace', icon: FolderOpen },
        ...workbenchItems,
        ...customItems,
      ],
    };
  }, [i18n.language, taskCounts, t, webuiContractPages, webuiContractWorkspaces, workspacePageOrders]);

  const workshopSections = useMemo<NavSection[]>(() => [
    { id: 'orchestration', name: t('capabilityOrchestration'), items: [
      { name: t('agents'), href: '/agents', icon: Bot },
      { name: t('skills'), href: '/skills', icon: Sparkles },
      { name: t('workflows'), href: '/workflows', icon: Workflow },
    ] },
    { id: 'knowledge-memory', name: t('knowledgeAndMemory'), items: [
      { name: t('knowledgeBase'), href: '/workspace?tab=knowledge', icon: Database },
      { name: t('memory'), href: '/workspace?tab=memory', icon: Brain },
    ] },
    { id: 'tools-models', name: t('toolsAndModels'), items: [
      { name: t('tools'), href: '/tools', icon: Wrench },
      { name: t('deviceIntegration'), href: '/devices', icon: ServerCog },
      { name: t('models'), href: '/models', icon: Brain },
      { name: t('channels'), href: '/channels', icon: Radio },
      { name: t('hub', { productName }), href: '/hub', icon: Blocks },
      ...extensionNavItems.workshop,
    ] },
  ], [extensionNavItems, productName, t]);

  const sceneSections = useMemo(() => {
    const map = new Map<string, NavSection[]>();
    for (const workspace of openSceneWorkspaces) {
      const readyPages = (pages: WebUIContractWorkspaceListItem['pages']) => pages.filter((page) => page.enabled && page.buildStatus === 'ready');
      const groups: NavSection[] = (workspace.sections?.length ?? 0) > 0
        ? buildWebUIContractWorkspaceSections(workspace, i18n.language).reduce<NavSection[]>((result, section) => {
          const pages = workspacePageOrders.apply(`${workspace.id}:${section.id}`, readyPages(section.pages));
          if (section.flat) {
            // One item named by the section; consecutive flat sections share a header-less group.
            const page = pages.find((item) => item.id === section.defaultPageId) ?? pages[0];
            if (!page) return result;
            const item: NavItem = {
              pageId: page.id,
              name: workspace.id === CODE_AUDIT_WORKSPACE_ID && section.id === 'home' ? t('codeAuditProjects') : section.label,
              href: workspaceSectionHref(workspace.route, section, page.id),
              icon: resolveWebUIContractPageIcon(section.icon || page.icon),
            };
            const last = result[result.length - 1];
            if (last && !last.name) last.items.push(item);
            else result.push({ id: `scene:${workspace.id}:${section.id}`, items: [item] });
            return result;
          }
          result.push({
            id: `scene:${workspace.id}:${section.id}`,
            name: section.label,
            collapsible: true,
            items: pages.map((page) => ({
              pageId: page.id,
              name: page.title,
              href: workspaceSectionHref(workspace.route, section, page.id),
              icon: resolveWebUIContractPageIcon(page.icon),
            } as NavItem)),
          });
          return result;
        }, [])
        : [{
          id: `scene:${workspace.id}`,
          items: workspacePageOrders
            .apply(workspace.id, readyPages(buildWebUIContractWorkspacePageList(workspace, i18n.language)))
            .map((page) => ({
              pageId: page.id,
              name: page.title,
              href: `${workspace.route}/${page.id}`,
              icon: resolveWebUIContractPageIcon(page.icon),
            } as NavItem)),
        }];
      map.set(sceneNavWorkspace(workspace.id), groups.filter((group) => group.items.length > 0));
    }
    return map;
  }, [i18n.language, openSceneWorkspaces, workspacePageOrders, t]);

  // The scene management menu: the manager itself, then every installed,
  // switched-on scene the user may use, filed by its business category. A
  // scene still to configure opens its configuration; one with a WebUI opens
  // its workspace (under its own tab when pinned; here otherwise, its pages
  // listed under it while it is open); one without starts a Rex session that
  // references it. The scene manager's own page lists none of it: every suite's
  // scene has a card there. Its folded sidebar keeps the scene workspaces no
  // suite ships, which have none.
  const { sceneManagementSections, sceneManagerPageSections } = useMemo(() => {
    const manager: NavSection = {
      id: SCENE_MANAGEMENT,
      items: [{ name: t('sceneManagement'), href: SCENE_SUITES_PATH, icon: Layers }],
    };
    const uncategorized = t('socUncategorized', { defaultValue: '未分类' });
    const categories = sceneCategories(sceneSuites, uncategorized);
    const activeWorkspaceId = workspaceIdFromPath(location.pathname);
    // A scene with a WebUI: its entry, and while it is open (and not pinned: a
    // pinned one keeps its own sidebar) the links of its own sidebar under it.
    const workspaceEntries = (workspace: WebUIContractWorkspaceListItem, name: string): NavItem[] => {
      const item: NavItem = {
        name,
        href: workspace.route,
        icon: sceneHeaderIcon(workspace),
        plain: true,
        standaloneHref: standaloneSceneHref(workspace.route),
      };
      if (tabbedSceneIds.has(workspace.id) || activeWorkspaceId !== workspace.id) return [item];
      const pages = (sceneSections.get(sceneNavWorkspace(workspace.id)) ?? [])
        .flatMap((group) => group.items)
        .map((page) => ({ ...page, indent: true }));
      return [item, ...pages];
    };
    // Scene workspaces no suite ships (a project's own, under development) are listed with the uncategorized scenes.
    const unclaimed = openSceneWorkspaces
      .filter((workspace) => !sceneSuites.some((suite) => suite.workspaceId === workspace.id))
      .map((workspace) => workspaceEntries(workspace, getLocalizedWebUIContractTitle(workspace, i18n.language)));
    if (unclaimed.length > 0 && !categories.some((category) => category.name === uncategorized)) {
      categories.push({ name: uncategorized, suites: [] });
    }
    const menu: NavSection[] = [manager, ...categories.map(({ name, suites }) => {
      // One list per scene: its entry, and its pages while it is open; none when it cannot be opened.
      const entries = suites.map((suite): NavItem[] => {
        const label = (i18n.language.toLowerCase().startsWith('zh') && suite.nameCn) ? suite.nameCn : suite.name;
        if (suite.configured === false) {
          return [{
            name: label,
            href: `${SCENE_SUITES_PATH}?scene=${encodeURIComponent(suite.id)}&tab=${suite.canMaintain ? 'workbench' : 'detail'}&detail=overview`,
            icon: Layers,
            // Waiting for its configuration, or (nothing to fill in) its check did not pass.
            status: suite.configState === 'failed'
              ? t('socCheckFailed', { defaultValue: '验证未通过' })
              : t('socNeedsConfig', { defaultValue: '待配置' }),
            plain: true,
          } as NavItem];
        }
        const workspace = suite.hasWebui ? sceneWorkspaces.find((item) => item.id === suite.workspaceId) : undefined;
        if (suite.hasWebui) {
          if (!workspace || !isOpenSceneWorkspace(workspace)) return [];
          return workspaceEntries(workspace, label);
        }
        return [{ name: label, href: `${SCENE_SUITES_PATH}?use=${encodeURIComponent(suite.id)}`, icon: Layers, action: 'scene-use', suiteId: suite.id, plain: true } as NavItem];
      });
      if (name === uncategorized) entries.push(...unclaimed);
      return {
        id: `${SCENE_MANAGEMENT}:${name}`,
        name,
        collapsible: true,
        // The scenes the category lists, not their pages.
        count: entries.filter((items) => items.length > 0).length,
        items: entries.flat(),
      };
    }).filter((section) => section.items.length > 0)];
    const managerPage: NavSection[] = unclaimed.length > 0
      ? [{ id: `${SCENE_MANAGEMENT}:unclaimed`, items: unclaimed.flat() }]
      : [];
    return { sceneManagementSections: menu, sceneManagerPageSections: managerPage };
  }, [i18n.language, location.pathname, openSceneWorkspaces, sceneSections, sceneSuites, sceneWorkspaces, t, tabbedSceneIds]);

  const { groups: settingsGroups } = useSettingsSectionGroups();
  const settingsSection = useMemo<NavSection>(() => ({
    id: 'settings',
    name: t('systemConfiguration'),
    items: settingsGroups.flatMap((group) => group.items)
      .map((item) => ({ name: item.name, href: `/settings/${item.id}`, icon: item.icon, count: item.count })),
  }), [settingsGroups, t]);
  const viewingConfiguration = routeNav.kind === 'settings';
  const showSessionHistory = !viewingConfiguration && currentWorkspace === AGENT_WORKSPACE;

  const visibleSections = useMemo<NavSection[]>(() => {
    if (viewingConfiguration) return [settingsSection];
    if (currentWorkspace === AGENT_WORKSPACE) return [workbenchSection];
    if (currentWorkspace === AGENT_WORKSHOP) return workshopSections;
    if (currentWorkspace === SCENE_MANAGEMENT) {
      // Until the scenes are read, no workspace is known to be one no suite ships.
      if (viewingScenes) return navStateReady ? sceneManagerPageSections : [];
      return sceneManagementSections;
    }
    return sceneSections.get(currentWorkspace) ?? [];
  }, [viewingConfiguration, settingsSection, workbenchSection, workshopSections, currentWorkspace, viewingScenes, navStateReady, sceneManagerPageSections, sceneManagementSections, sceneSections]);
  // With nothing to list, the scene manager's page does without the sidebar on a wide screen: the
  // account menu goes to the place the page gives it. A narrow screen keeps the sidebar's drawer.
  const sidebarHidden = viewingScenes && visibleSections.length === 0 && accountSlot !== null;
  // One account menu, where it is on screen: a menu left open where it no longer shows goes with its place.
  const accountInSlot = sidebarHidden && wideScreen;

  // ── Keep-alive panes: every visited nav href stays mounted ────────────────
  const allNavItems = useMemo<NavItem[]>(() => {
    const items = [...workbenchSection.items, ...workshopSections.flatMap((section) => section.items)];
    for (const groups of sceneSections.values()) for (const group of groups) items.push(...group.items);
    // A scene still to configure links into the scene manager, which is its own
    // pane: as a pane of its own the manager would mount again whenever the
    // address moved between the two (and lose the conversation on screen).
    for (const section of sceneManagementSections) {
      items.push(...section.items.filter((item) => !item.action && !item.href.startsWith(`${SCENE_SUITES_PATH}?`)));
    }
    return items;
  }, [workbenchSection, workshopSections, sceneSections, sceneManagementSections]);
  const navItemsFlat = useMemo(() => {
    const seen = new Set<string>();
    const items: NavItem[] = [];
    for (const item of allNavItems) {
      if (seen.has(item.href)) continue;
      seen.add(item.href);
      items.push(item);
    }
    return items;
  }, [allNavItems]);

  const isNavItemActive = useCallback((href: string) => {
    if (href.startsWith('/settings/')) return location.pathname === href;
    const active = findActiveTabHref(navItemsFlat.map((item) => item.href), location.pathname, location.search);
    return active === href;
  }, [location.pathname, location.search, navItemsFlat]);

  const activeTabHref = useMemo(
    () => findActiveTabHref(navItemsFlat.map((item) => item.href), location.pathname, location.search),
    [location.pathname, location.search, navItemsFlat],
  );
  const currentLocationPath = rememberedPath(location.pathname, location.search);

  useEffect(() => {
    if (!activeTabHref) return;
    const stored = openTabRecordsRef.current;
    const existing = stored.find((record) => record.href === activeTabHref);
    if (existing && existing.path === currentLocationPath) return;
    setOpenTabRecords(existing
      ? stored.map((record) => (record.href === activeTabHref ? { ...record, path: currentLocationPath } : record))
      : [...stored, { href: activeTabHref, path: currentLocationPath }]);
  }, [activeTabHref, currentLocationPath, setOpenTabRecords]);

  const openTabs = useMemo(() => {
    const tabs = resolveOpenTabs(navItemsFlat, openTabRecords).map((tab) => ({ href: tab.href, path: tab.path }));
    if (activeTabHref && !tabs.some((tab) => tab.href === activeTabHref)) {
      tabs.push({ href: activeTabHref, path: currentLocationPath });
    }
    return tabs;
  }, [activeTabHref, currentLocationPath, navItemsFlat, openTabRecords]);

  const keepAlivePanes = useMemo(() => {
    const panes = openTabs.map((tab) => ({ href: tab.href }));
    return activeTabHref ? panes : [...panes, { href: TRANSIENT_PANE_HREF }];
  }, [activeTabHref, openTabs]);
  const activePaneHref = activeTabHref ?? TRANSIENT_PANE_HREF;
  const openTabPathByHref = useMemo(() => {
    const map = new Map<string, string>();
    for (const tab of openTabs) map.set(tab.href, tab.path);
    return map;
  }, [openTabs]);
  // An entry reopens where it was left, but the entry on screen goes back to
  // its own page (from a project in the project list to the list itself).
  const navItemPath = useCallback(
    (href: string) => {
      if (href === '/workspace') return '/workspace?tab=files';
      return href === activeTabHref ? href : openTabPathByHref.get(href) ?? href;
    },
    [activeTabHref, openTabPathByHref],
  );

  // A scene whose workspace closed (uninstalled, disabled or locked by an
  // extension) cannot stay on screen: fall back to its suite manager.
  // A scene that is not pinned renders under scene management, so its route is
  // not a scene module: the path itself says which scene workspace is open.
  const pathWorkspaceId = workspaceIdFromPath(location.pathname);
  const routeSceneId = pathWorkspaceId && (
    (routeWorkspace && sceneWorkspaceIdOf(routeWorkspace))
    || sceneWorkspaces.some((workspace) => workspace.id === pathWorkspaceId)
  ) ? pathWorkspaceId : null;
  useEffect(() => {
    if (!navStateReady || webuiContractNavError || viewingScenes || !routeSceneId) return;
    if (!openSceneWorkspaces.some((workspace) => workspace.id === routeSceneId)) {
      // A scene still waiting for its configuration check: the scene manager
      // opens it and says why its workspace does not open yet.
      const closed = sceneWorkspaces.find((workspace) => workspace.id === routeSceneId);
      navigate(
        closed?.lockReason === 'unconfigured'
          ? `${SCENE_SUITES_PATH}?workspace=${encodeURIComponent(routeSceneId)}&reason=unconfigured`
          : SCENE_SUITES_PATH,
        { replace: true },
      );
    }
  }, [navStateReady, navigate, openSceneWorkspaces, routeSceneId, sceneWorkspaces, viewingScenes, webuiContractNavError]);

  const selectWorkspace = useCallback((workspaceId: NavWorkspaceId) => {
    setSidebarOpen(false);
    if (workspaceId === AGENT_WORKSPACE && routeNav.kind === 'settings') {
      navigate(AGENT_WORKSPACE_DEFAULT_PATH);
      return;
    }
    if (workspaceId === currentWorkspace && routeNav.kind === 'workspace') return;
    const paths = workspacePathsRef.current;
    const stored = paths[workspaceId];
    if (stored && pathNavigation(stored) === workspaceId) {
      navigate(stored);
      return;
    }
    if (workspaceId === AGENT_WORKSPACE) {
      navigate(AGENT_WORKSPACE_DEFAULT_PATH);
      return;
    }
    if (workspaceId === AGENT_WORKSHOP) {
      navigate(AGENT_WORKSHOP_DEFAULT_PATH);
      return;
    }
    if (workspaceId === SCENE_MANAGEMENT) {
      navigate(SCENE_SUITES_PATH);
      return;
    }
    const sceneId = sceneWorkspaceIdOf(workspaceId);
    const workspace = openSceneWorkspaces.find((item) => item.id === sceneId);
    if (workspace) navigate(workspace.route);
  }, [currentWorkspace, navigate, openSceneWorkspaces, pathNavigation, routeNav.kind]);

  const toggleNavSection = useCallback((sectionId: string) => {
    setCollapsedNavSectionIds((current) => {
      const next = new Set(current);
      if (next.has(sectionId)) next.delete(sectionId);
      else next.add(sectionId);
      return next;
    });
  }, []);

  const openManualUpdateCheck = useCallback(() => {
    setUpdateInfo(null);
    setUpdateCheckForced(true);
    void findEnterpriseUpdate().finally(requestUpdate);
  }, [findEnterpriseUpdate, requestUpdate]);

  const handleLogout = useCallback(async () => {
    const ok = await confirm({
      title: t('logout'),
      description: t('logoutConfirm'),
      confirmText: t('logout'),
    });
    if (ok) void logout();
  }, [confirm, logout, t]);

  const openShortcuts = useCallback(() => {
    void confirm({
      title: t('shortcutsTitle'),
      description: t('shortcutsBody'),
      confirmText: t('gotIt'),
      hideCancel: true,
    });
  }, [confirm, t]);

  const displayVersion = formatUpdateVersion(currentVersion);
  const accountInitial = (user?.username || productName || 'F').trim().charAt(0).toUpperCase();
  const accountRoleLabel = user?.role === 'admin' ? tAuth('admin.roleAdmin') : tAuth('admin.roleMember');
  const hasVisibleUpdate = hasUpdate && canManageUpdates;
  const versionUpdate = hasVisibleUpdate
    ? { title: t('hasNewVersion', { version: formatUpdateVersion(latestVersion) || '' }), onClick: requestUpdate }
    : null;

  const navLinkClass = (active: boolean) => `flex items-center rounded-lg transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ui-focus ${folded ? 'justify-center p-2.5' : 'gap-3 px-3 py-2 text-sm'} ${
    active
      ? 'bg-ui-selected font-medium text-ui-text'
      : 'font-normal text-ui-text hover:bg-ui-hover hover:text-ui-text'
  }`;

  const renderNavItem = (item: NavItem) => {
    const active = isNavItemActive(item.href);
    const iconClass = `h-5 w-5 shrink-0 stroke-[1.75] ${
      item.accent ? 'text-red-500' : 'text-ui-text'
    }`;
    // A scene in the scene management menu shows no icon in the expanded sidebar; folded, the icon is all there is.
    const plain = Boolean(item.plain) && !folded;
    if (item.action === 'scene-use' && item.suiteId) {
      const suiteId = item.suiteId;
      return (
        <button
          key={item.href}
          type="button"
          onClick={() => {
            setSidebarOpen(false);
            void openSceneForUse({ id: suiteId }, navigate).catch(() => navigate(`${SCENE_SUITES_PATH}?scene=${encodeURIComponent(suiteId)}&tab=detail&detail=overview`));
          }}
          title={folded ? item.name : undefined}
          data-tip={folded ? item.name : undefined}
          className={`w-full ${navLinkClass(false)} ${plain ? PLAIN_NAV_ITEM_CLASS : ''}`}
        >
          {!plain && <item.icon aria-hidden="true" className={iconClass} />}
          {!folded && <span className="min-w-0 flex-1 truncate text-left">{item.name}</span>}
        </button>
      );
    }
    if (item.action === 'new-chat') {
      return (
        <button
          key={item.href}
          type="button"
          onClick={newChat}
          title={folded ? item.name : undefined}
          data-tip={folded ? item.name : undefined}
          className={`w-full ${navLinkClass(false)} ${item.accent ? 'text-red-600 dark:text-red-400' : ''}`}
        >
          <item.icon aria-hidden="true" className={iconClass} />
          {!folded && <span className="min-w-0 flex-1 truncate text-left">{item.name}</span>}
        </button>
      );
    }
    // The folded sidebar has room for the scene's icon only.
    const standaloneHref = folded ? undefined : item.standaloneHref;
    const link = (
      <Link
        key={item.href}
        to={navItemPath(item.href)}
        onClick={() => setSidebarOpen(false)}
        aria-current={active ? 'page' : undefined}
        title={folded ? item.name : undefined}
        data-tip={folded ? item.name : undefined}
        className={`${navLinkClass(active)} ${item.indent && !folded ? 'ml-6' : ''} ${plain ? PLAIN_NAV_ITEM_CLASS : ''} ${standaloneHref ? STANDALONE_ROOM_CLASS : ''}`}
      >
        {!plain && <item.icon aria-hidden="true" className={item.indent ? 'h-4 w-4 shrink-0 stroke-[1.75] text-ui-secondary' : iconClass} />}
        {!folded && (
          <>
            <span className="min-w-0 flex-1 truncate">{item.name}</span>
            {item.status ? <span className="shrink-0 text-xs font-normal text-amber-600">{item.status}</span> : null}
            {item.count ? <span className="shrink-0 rounded-full bg-ui-subtle px-1.5 text-xs font-normal text-ui-secondary">{item.count}</span> : null}
          </>
        )}
      </Link>
    );
    if (!standaloneHref) return link;
    const standaloneLabel = t('openSceneStandalone', { name: item.name });
    // Next to the scene's own link, not inside it: a link cannot hold another one.
    return (
      <div key={item.href} className="relative">
        {link}
        <Link
          to={standaloneHref}
          target="_blank"
          rel="noopener noreferrer"
          title={standaloneLabel}
          aria-label={standaloneLabel}
          data-scene-standalone
          className={STANDALONE_BUTTON_CLASS}
        >
          <ExternalLink aria-hidden="true" className="h-3.5 w-3.5 stroke-[1.75]" />
        </Link>
      </div>
    );
  };

  const navigation = (
      <nav aria-label={t('moduleNavigation')} className={`min-h-0 flex-1 overflow-y-auto overflow-x-hidden py-3 ${folded ? 'px-2' : 'px-3'}`}>
        {visibleSections.map((section) => {
          const sectionCollapsed = !folded && Boolean(section.collapsible) && collapsedNavSectionIds.has(section.id);
          return (
            <div key={section.id} className="mb-4">
              {!folded && section.name && (
                <h3 className="mb-1 px-3 text-xs font-medium uppercase tracking-wide text-ui-secondary">
                  {section.collapsible ? (
                    <button type="button" onClick={() => toggleNavSection(section.id)} aria-expanded={!sectionCollapsed}
                      className="flex h-6 w-full items-center justify-between rounded transition-colors hover:text-ui-text focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ui-focus">
                      {section.count === undefined ? (
                        <>
                          <span className="min-w-0 truncate">{section.name}</span>
                          <ChevronRight aria-hidden="true" className={`ml-2 h-3.5 w-3.5 shrink-0 transition-transform ${sectionCollapsed ? '' : 'rotate-90'}`} />
                        </>
                      ) : (
                        // A category of the scene management menu: the arrow first, the number of its scenes last.
                        <>
                          <ChevronRight aria-hidden="true" className={`mr-1.5 h-3.5 w-3.5 shrink-0 transition-transform ${sectionCollapsed ? '' : 'rotate-90'}`} />
                          <span className="min-w-0 flex-1 truncate text-left">{section.name}</span>
                          {' '}
                          <span className="ml-2 shrink-0 font-normal tabular-nums">{section.count}</span>
                        </>
                      )}
                    </button>
                  ) : section.name}
                </h3>
              )}
              {!sectionCollapsed && <div className="space-y-0.5">{section.items.map(renderNavItem)}</div>}
            </div>
          );
        })}
      </nav>
  );

  const accountMenu = (menuCollapsed: boolean) => (
    <AccountMenu
      collapsed={menuCollapsed}
      username={user?.username || productName}
      roleLabel={accountRoleLabel}
      initial={accountInitial}
      version={displayVersion}
      update={versionUpdate}
      extensionItems={extensionNavItems.accountMenu}
      onCheckUpdate={openManualUpdateCheck}
      onNavigate={() => setSidebarOpen(false)}
      onLogout={() => void handleLogout()}
      onOpenDialog={setAccountDialog}
    />
  );

  const sidebar = (
    <div className="flex h-full flex-col overflow-hidden">
      <SidebarHistorySplit
        enabled={showSessionHistory && !folded}
        navigation={navigation}
        history={showSessionHistory ? (
          <SessionHistoryPanel collapsed={folded} onExpandSidebar={() => setCollapsed(false)} onNavigate={() => setSidebarOpen(false)} />
        ) : null}
      />
      <div className={`shrink-0 border-t border-ui-border ${folded ? 'p-2' : 'p-3'}`}>
        {accountInSlot ? null : accountMenu(folded)}
      </div>
    </div>
  );

  return (
    <div
      className="min-h-screen bg-ui-canvas text-ui-text"
      style={{
        '--sidebar-width': `${folded ? 64 : sidebarResize.width}px`,
        '--sidebar-expanded-width': `${sidebarResize.width}px`,
      } as CSSProperties}
    >
      <LazyLoadErrorBoundary mode="overlay">
        <Suspense fallback={null}>
          {onboardingOpen && <OnboardingModal onClose={handleCloseOnboarding} />}
        </Suspense>
        {/* One boundary per modal. Sharing a single Suspense meant that whenever
            one of these chunks started loading, the fallback replaced the others
            -- so a notification arriving while the update dialog was open blanked
            the dialog out from under the reader. */}
        <Suspense fallback={null}>
          {updateState !== 'idle' && (updateState === 'visible' || !onboardingOpen) && (
            <UpdateModal
              // A new dialog when the machine changes sides (a licence lapsed, or taken): what it showed
              // and would do were the other side's.
              key={enterpriseUpdate ? 'enterprise' : 'release'}
              initialInfo={updateInfo}
              forceInitialCheck={updateCheckForced || updateInfo === null}
              // The channel the reminder checked; a stock build leaves it to the server.
              {...(registry.updateChannel ? { channel: registry.updateChannel } : {})}
              enterprise={enterpriseUpdate}
              resolveEnterprise={findEnterpriseUpdate}
              {...(registry.releaseUpdate ? { releaseUpdate: registry.releaseUpdate } : {})}
              canUpgrade={canManageUpdates}
              onPresented={handleUpdatePresented}
              onClose={closeUpdate}
              onDismiss={closeUpdate}
            />
          )}
        </Suspense>
        <Suspense fallback={null}>
          {visibleNotifications.length > 0 && (
            <NotificationModal
              notifications={visibleNotifications}
              acknowledgingIds={acknowledgingNotificationIds}
              onAcknowledge={closeVisibleNotification}
              onClose={closeVisibleNotification}
              onDismissForever={dismissVisibleNotificationForever}
            />
          )}
        </Suspense>
      </LazyLoadErrorBoundary>

      <WorkspaceHeader
        productName={productName}
        logoUrl={logoUrl}
        workspaces={headerWorkspaces}
        // A scene page's module is known once the workspaces and pins are; any other page's at once.
        currentWorkspace={routeNav.kind === 'workspace' && (navStateReady || !pathWorkspaceId) ? currentWorkspace : null}
        onSelectWorkspace={selectWorkspace}
        hasUnseenSuites={hasUnseenSuites}
        modulesHidden={standalone}
        moduleActions={<ScenePinMenu suites={sceneSuites} />}
        notifications={notifications}
        onOpenNotification={(notification) => {
          setUpdateNotification(notification.id === updateNotification?.id ? notification : updateNotification);
          if (notification.id.startsWith('whats-new-')) requestUpdate();
        }}
        taskCounts={taskCounts ? { running: taskCounts.running ?? 0, queued: taskCounts.queued ?? 0 } : null}
        accessPending={pluginAccess?.enabled ? pluginAccess.pending : 0}
        accessLinks={Boolean(pluginAccess?.enabled)}
        onOpenShortcuts={openShortcuts}
        onOpenMobileNav={() => setSidebarOpen(true)}
      />

      {sidebarOpen && <div className="fixed inset-0 top-14 z-30 bg-black/40 lg:hidden" onClick={() => setSidebarOpen(false)} />}

      <aside
        id="layout-sidebar"
        className={`fixed bottom-0 left-0 top-14 z-40 w-[var(--sidebar-width)] border-r border-ui-border bg-ui-sidebar transition-transform lg:translate-x-0 ${sidebarOpen ? 'translate-x-0' : '-translate-x-full'} ${sidebarHidden ? 'lg:hidden' : ''}`}
      >
        {sidebar}
        {!folded && (
          <div
            role="separator"
            tabIndex={0}
            aria-label={t('resizeNav')}
            aria-orientation="vertical"
            aria-controls="layout-sidebar"
            aria-valuemin={sidebarResize.minimum}
            aria-valuemax={sidebarResize.maximum}
            aria-valuenow={sidebarResize.width}
            className="absolute inset-y-0 -right-1 z-10 hidden w-2 touch-none cursor-col-resize outline-none focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-ui-focus lg:block"
            {...sidebarResize.handleProps}
          />
        )}
        {/* The scene manager's page folds the sidebar itself: nothing there to unfold. */}
        {!viewingScenes && (
          <button
            type="button"
            onClick={toggleCollapsed}
            // A soft, borderless handle stays flush with the sidebar edge in both states.
            className="absolute -right-px top-1/2 z-20 hidden h-24 w-[18px] -translate-y-1/2 items-center justify-center rounded-l-xl border-0 bg-black/[0.06] text-ui-muted transition-colors hover:bg-black/10 hover:text-ui-text dark:bg-white/[0.08] dark:hover:bg-white/[0.12] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ui-focus lg:flex"
            aria-expanded={!collapsed}
            aria-label={collapsed ? t('expandNav') : t('collapseNav')}
            title={collapsed ? t('expandNav') : t('collapseNav')}
          >
            {collapsed ? <ChevronRight aria-hidden="true" className="h-3.5 w-3.5 shrink-0" /> : <ChevronLeft aria-hidden="true" className="h-3.5 w-3.5 shrink-0" />}
          </button>
        )}
      </aside>

      <div className={`flex h-screen flex-col pt-14 max-md:h-[100dvh] ${sidebarHidden ? '' : 'lg:pl-[var(--sidebar-width)]'} ${sidebarResize.dragging ? '' : 'transition-[padding]'}`}>
        {/* In the flow under the fixed header: a fixed banner would either hide under it or cover it. */}
        <BackendStatusBanner inline />
        <InstallationResultBanner />
        <main className="relative flex-1 overflow-hidden bg-ui-canvas">
          <LayoutAccountSlotContext.Provider value={setAccountSlot}>
            <KeepAlivePanes panes={keepAlivePanes} activeHref={activePaneHref} location={location} routes={contentRoutes} />
          </LayoutAccountSlotContext.Provider>
        </main>
        <AccountMenuDialog
          item={accountDialog}
          onClose={() => {
            setAccountDialog(null);
            setSidebarOpen(false);
          }}
        />
        {accountInSlot && accountSlot && createPortal(
          <div className="border-t border-ui-border py-3">{accountMenu(false)}</div>,
          accountSlot,
        )}
      </div>
    </div>
  );
}
