import { useCallback, useContext, useEffect, useMemo, useRef, useState, type DragEvent } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { AlertCircle, Layers, Loader2, Pin, RefreshCw, Search } from 'lucide-react';
import { hubAPI, HubStreamError, type HubInstallProgressEvent, type HubSceneSuite } from '@/api/hub';
import { sceneSuitesAPI, type SceneGroups } from '@/api/sceneSuites';
import ExtensionSlot from '@/components/extensions/ExtensionSlot';
import { useConfirm } from '@/components/common/ConfirmDialog';
import { useToast } from '@/components/common/Toast';
import PluginViewToggle from '@/components/plugin-groups/PluginViewToggle';
import { useProtectedHubUpdate } from '@/components/hub/useProtectedHubUpdate';
import { notifySceneSuitesChanged, useSceneSuiteUpdates } from '@/hooks/useSceneSuiteUpdates';
import { useWebUIContractPages } from '@/hooks/useWebUIContractPages';
import { usePluginViewMode } from '@/hooks/usePluginViewMode';
import { isOpenSceneWorkspace } from '@/utils/navPartitions';
import { sceneSuiteErrorCode, sceneSuiteErrorMessage } from '@/utils/sceneSuites';
import { standaloneSceneHref } from '@/utils/standaloneScene';
import {
  DEFAULT_FILTERS,
  PAGE_SIZE_OPTIONS,
  canOpenDetail,
  canPin,
  displayName,
  filterScenes,
  groupCounts,
  isDeletable,
  isInstalled,
  isPinned,
  isRemoval,
  opensInTab,
  pageCount,
  pageOf,
  sourceCounts,
  type PrimaryAction,
  type RunningOperation,
  type SceneFilters,
  type SourceFilter,
} from './model';
import FilterMenu from './components/FilterMenu';
import GroupDialog, { type GroupDialogState } from './components/GroupDialog';
import OperationDock, {
  advanceOperation,
  applyStreamEvent,
  completeOperation,
  createOperation,
  failOperation,
  type OperationProgress,
} from './components/OperationDock';
import SceneCard, { type SceneItemHandlers } from './components/SceneCard';
import { PaneActiveContext } from '@/components/layout/PaneActiveContext';
import { LayoutAccountSlotContext } from '@/components/layout/LayoutAccountSlot';
import SceneDrawer, { type DetailTab, type DrawerTab } from './components/SceneDrawer';
import SceneGroupsPanel, { SCENE_DRAG_TYPE } from './components/SceneGroupsPanel';
import SceneTable from './components/SceneTable';
import UninstallDialog, { type UninstallMode } from './components/UninstallDialog';
import { openSceneForUse } from './useScene';

const EMPTY_GROUPS: SceneGroups = { groups: [], members: {} };

/** Refused because another install, update or uninstall of the scene is running: this one did not start. */
const isBusy = (err: unknown) => sceneSuiteErrorCode(err) === 'scene_busy';

/**
 * 场景管理: every scene the user may see, built-in ones first in their package
 * order, then custom ones by install time; grouped per user, filtered by
 * source, install and switch state, searched and paged. A card opens the
 * scene's drawer (详情 / 工作台), and a scene that opens has a button that opens
 * it in a browser tab of its own; installs, updates and uninstalls report in
 * the bottom-right window and keep running when it is closed.
 */
export default function SceneSuitesPage() {
  const { t, i18n } = useTranslation('sceneSuites');
  const zh = i18n.language.toLowerCase().startsWith('zh');
  const toast = useToast();
  const confirm = useConfirm();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const { suites, loading, error, refetch } = useSceneSuiteUpdates({ viewingScenes: true });
  const { workspaces: sceneWorkspaces, refetch: refetchWorkspaces } = useWebUIContractPages();
  const [groups, setGroups] = useState<SceneGroups>(EMPTY_GROUPS);
  const [filters, setFilters] = useState<SceneFilters>(DEFAULT_FILTERS);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState<number>(PAGE_SIZE_OPTIONS[0]);
  const [view, setView] = usePluginViewMode('scene-suites', 'cards');
  const [operations, setOperations] = useState<OperationProgress[]>([]);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [groupDialog, setGroupDialog] = useState<GroupDialogState | null>(null);
  const [groupBusy, setGroupBusy] = useState(false);
  const [groupError, setGroupError] = useState<string | null>(null);
  // 卸载 of a custom scene that can be deleted: 仅卸载 or 卸载并删除, answered once.
  const [uninstallAsk, setUninstallAsk] = useState<{ description: string; resolve: (mode: UninstallMode | null) => void } | null>(null);
  const protectedUpdate = useProtectedHubUpdate();
  // A page kept alive in a hidden tab must not move the address bar of the tab on screen.
  const paneActive = useContext(PaneActiveContext);
  // The layout's sidebar would only repeat the cards: on a wide screen this page does without it,
  // and the account menu that ends it goes to the foot of the groups column instead.
  const accountSlot = useContext(LayoutAccountSlotContext);
  // Set again on every mount: a page kept alive in a hidden pane (and React's
  // StrictMode) runs the cleanup and then the effect once more.
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  const drawerSuiteId = searchParams.get('scene');
  const drawerTab: DrawerTab = searchParams.get('tab') === 'workbench' ? 'workbench' : 'detail';
  const detailTab = (['overview', 'files', 'deps', 'permissions', 'versions'] as DetailTab[])
    .find((item) => item === searchParams.get('detail')) ?? 'overview';
  const drawerSuite = drawerSuiteId ? suites.find((suite) => suite.id === drawerSuiteId) ?? null : null;

  const setDrawer = useCallback((suiteId: string | null, tab: DrawerTab = 'detail', detail: DetailTab = 'overview') => {
    const next = new URLSearchParams(searchParams);
    next.delete('workspace');
    next.delete('reason');
    if (!suiteId) {
      next.delete('scene');
      next.delete('tab');
      next.delete('detail');
    } else {
      next.set('scene', suiteId);
      next.set('tab', tab);
      next.set('detail', detail);
    }
    setSearchParams(next, { replace: !suiteId });
  }, [searchParams, setSearchParams]);

  const loadGroups = useCallback(async () => {
    try {
      const { data } = await sceneSuitesAPI.groups();
      if (mounted.current) setGroups(data);
    } catch {
      // Groups are a convenience: the scenes stay listed without them.
    }
  }, []);
  useEffect(() => { void loadGroups(); }, [loadGroups, suites]);

  // Each of these effects acts once per address: a notice re-renders the page (the toast
  // context changes) before the new address is in, and must not run the effect again.
  const handledWorkspaceParam = useRef<string | null>(null);
  const handledLostDrawer = useRef<string | null>(null);

  // A workspace that closed sends the user here (?workspace=…): open that scene.
  useEffect(() => {
    const workspaceId = searchParams.get('workspace');
    if (!workspaceId) {
      handledWorkspaceParam.current = null;
      return;
    }
    if (loading || !paneActive) return;
    const key = `${workspaceId}\u0000${searchParams.get('reason') ?? ''}`;
    if (handledWorkspaceParam.current === key) return;
    handledWorkspaceParam.current = key;
    const owner = suites.find((suite) => suite.workspaceId === workspaceId);
    if (owner && searchParams.get('reason') === 'unconfigured' && owner.configured === false) {
      toast.info(t('notice.workspaceUnconfigured', { name: displayName(owner, zh) }));
    }
    if (owner && canOpenDetail(owner)) {
      setDrawer(owner.id, owner.configured === false && owner.canMaintain ? 'workbench' : 'detail');
    } else {
      setDrawer(null);
    }
  }, [loading, paneActive, searchParams, setDrawer, suites, t, toast, zh]);

  // A drawer whose scene became locked or invisible closes; nothing more is read for it.
  useEffect(() => {
    if (!drawerSuiteId) {
      handledLostDrawer.current = null;
      return;
    }
    if (loading || !paneActive) return;
    if (!drawerSuite || !canOpenDetail(drawerSuite)) {
      if (handledLostDrawer.current === drawerSuiteId) return;
      handledLostDrawer.current = drawerSuiteId;
      setDrawer(null);
      if (suites.length > 0) toast.warning(t('drawer.accessLost'));
    }
  }, [drawerSuite, drawerSuiteId, loading, paneActive, setDrawer, suites.length, t, toast]);

  const filtered = useMemo(() => filterScenes(suites, filters, groups), [filters, groups, suites]);
  const pages = pageCount(filtered.length, pageSize);
  const visible = useMemo(() => pageOf(filtered, page, pageSize), [filtered, page, pageSize]);
  const counts = useMemo(() => sourceCounts(suites), [suites]);
  const groupTotals = useMemo(() => groupCounts(suites.filter((suite) => filters.source === 'all' || (filters.source === 'custom') === (suite.origin === 'custom')), groups), [filters.source, groups, suites]);
  useEffect(() => { if (page > pages) setPage(pages); }, [page, pages]);

  const updateFilters = (change: Partial<SceneFilters>) => {
    setFilters((current) => ({ ...current, ...change }));
    setPage(1);
  };

  const running = useCallback((suiteId: string): RunningOperation | null => {
    const operation = [...operations].reverse().find((item) => item.suiteId === suiteId);
    return operation ? { suiteId, kind: operation.kind, status: operation.status } : null;
  }, [operations]);

  const patchOperation = useCallback((key: string, change: (current: OperationProgress) => OperationProgress) => {
    setOperations((current) => current.map((item) => (item.key === key ? change(item) : item)));
  }, []);

  const startOperation = useCallback((progress: OperationProgress) => {
    // One window per scene and kind (the kinds that take a scene away count as one): a new attempt
    // replaces the finished one.
    const sameKind = (kind: OperationProgress['kind']) => kind === progress.kind || (isRemoval(kind) && isRemoval(progress.kind));
    setOperations((current) => [...current.filter((item) => !(item.suiteId === progress.suiteId && sameKind(item.kind) && item.status !== 'running')), progress]);
  }, []);

  const finished = useCallback(async () => {
    await notifySceneSuitesChanged();
    void loadGroups();
  }, [loadGroups]);

  const runInstall = useCallback(async (suite: HubSceneSuite) => {
    const name = displayName(suite, zh);
    const progress = createOperation('install', suite.id, name, suite.version);
    startOperation(progress);
    try {
      const preview = (await hubAPI.previewUpdate('component', suite.id)).data;
      patchOperation(progress.key, (current) => advanceOperation(current, 'parse'));
      if (preview.requiresConfirmation) {
        if (!await protectedUpdate.update('component', suite.id, preview)) {
          patchOperation(progress.key, (current) => failOperation(current, t('toast.actionFailed'), true));
          return;
        }
        patchOperation(progress.key, (current) => completeOperation(current));
      } else {
        await hubAPI.installStream('component', suite.id, (event: HubInstallProgressEvent) => {
          patchOperation(progress.key, (current) => applyStreamEvent(current, event));
        });
        patchOperation(progress.key, (current) => completeOperation(current));
      }
      toast.success(t('toast.installed'));
    } catch (err) {
      const message = sceneSuiteErrorMessage(err, t('toast.actionFailed'));
      const busy = isBusy(err);
      patchOperation(progress.key, (current) => failOperation(current, message, false, busy));
      if (busy) toast.warning(t('toast.busy', { name }), message);
      else toast.error(t('toast.installFailed', { name }), message);
    } finally {
      await finished();
    }
  }, [finished, patchOperation, protectedUpdate, startOperation, t, toast, zh]);

  const runUpdate = useCallback(async (suite: HubSceneSuite) => {
    const name = displayName(suite, zh);
    const progress = createOperation('update', suite.id, name, suite.version);
    startOperation(progress);
    try {
      const preview = (await hubAPI.previewUpdate('component', suite.id)).data;
      patchOperation(progress.key, (current) => advanceOperation(current, 'parse'));
      if (preview.requiresConfirmation) {
        if (!await protectedUpdate.update('component', suite.id, preview)) {
          patchOperation(progress.key, (current) => failOperation(current, t('toast.actionFailed'), true));
          return;
        }
      } else {
        await hubAPI.updateStream('component', suite.id, (event) => {
          patchOperation(progress.key, (current) => applyStreamEvent(current, event));
        });
      }
      patchOperation(progress.key, (current) => completeOperation(current));
      toast.success(t('toast.updated'));
    } catch (err) {
      const detail = err instanceof HubStreamError && err.detail && typeof err.detail === 'object'
        ? (err.detail as { message?: string }).message
        : undefined;
      const message = detail || sceneSuiteErrorMessage(err, t('toast.actionFailed'));
      const busy = isBusy(err);
      patchOperation(progress.key, (current) => failOperation(current, message, false, busy));
      if (busy) toast.warning(t('toast.busy', { name }), message);
      else toast.error(t('toast.updateFailed', { name }), message);
    } finally {
      await finished();
    }
  }, [finished, patchOperation, protectedUpdate, startOperation, t, toast, zh]);

  const askUninstall = useCallback((description: string) => new Promise<UninstallMode | null>((resolve) => {
    setUninstallAsk((current) => {
      // A newer request replaces an unanswered one; the older caller gets "cancel".
      current?.resolve(null);
      return { description, resolve };
    });
  }), []);

  const answerUninstall = useCallback((mode: UninstallMode | null) => {
    setUninstallAsk((current) => {
      current?.resolve(mode);
      return null;
    });
  }, []);

  // 卸载并删除: the uninstall, then the scene leaves the scene manager. Confirmed in 卸载's dialog.
  const runUninstallDelete = useCallback(async (suite: HubSceneSuite) => {
    const name = displayName(suite, zh);
    if (drawerSuiteId === suite.id) setDrawer(null);
    const progress = createOperation('uninstallDelete', suite.id, name, suite.installedVersion);
    startOperation(progress);
    let uninstalled = false;
    try {
      patchOperation(progress.key, (current) => advanceOperation(current, 'removeParts'));
      await hubAPI.uninstall('component', suite.id);
      uninstalled = true;
      patchOperation(progress.key, (current) => advanceOperation(current, 'deletePackage'));
      await sceneSuitesAPI.remove(suite.id);
      patchOperation(progress.key, (current) => completeOperation(current));
      toast.success(t('toast.uninstalledDeleted', { name }));
    } catch (err) {
      const message = sceneSuiteErrorMessage(err, t('toast.actionFailed'));
      const busy = !uninstalled && isBusy(err);
      // Uninstalled already: the scene stays listed as not installed, and 删除 (or 重试) deletes it.
      patchOperation(progress.key, (current) => failOperation(current, uninstalled ? t('progress.deleteAfterUninstall', { message }) : message, false, busy));
      if (busy) toast.warning(t('toast.busy', { name }), message);
      else toast.error(uninstalled ? t('toast.deleteFailedUninstalled', { name }) : t('toast.uninstallFailed', { name }), message);
    } finally {
      await finished();
    }
  }, [drawerSuiteId, finished, patchOperation, setDrawer, startOperation, t, toast, zh]);

  // 删除 of a custom scene that is not installed (never installed, only uninstalled, or a 卸载并删除 whose delete failed).
  const runDelete = useCallback(async (suite: HubSceneSuite) => {
    const name = displayName(suite, zh);
    const ok = await confirm({
      title: t('confirm.deleteTitle'),
      description: t('confirm.deleteBody', { name, version: `v${suite.version}` }),
      confirmText: t('confirm.deleteConfirm'),
      variant: 'danger',
    });
    if (!ok) return;
    if (drawerSuiteId === suite.id) setDrawer(null);
    const progress = createOperation('delete', suite.id, name, suite.version);
    startOperation(progress);
    try {
      patchOperation(progress.key, (current) => advanceOperation(current, 'deletePackage'));
      await sceneSuitesAPI.remove(suite.id);
      patchOperation(progress.key, (current) => completeOperation(current));
      toast.success(t('toast.deleted', { name }));
    } catch (err) {
      const message = sceneSuiteErrorMessage(err, t('toast.actionFailed'));
      const busy = isBusy(err);
      patchOperation(progress.key, (current) => failOperation(current, message, false, busy));
      if (busy) toast.warning(t('toast.busy', { name }), message);
      else toast.error(t('toast.deleteFailed', { name }), message);
    } finally {
      await finished();
    }
  }, [confirm, drawerSuiteId, finished, patchOperation, setDrawer, startOperation, t, toast, zh]);

  const runUninstall = useCallback(async (suite: HubSceneSuite) => {
    const name = displayName(suite, zh);
    const description = t('confirm.uninstallBody', {
      name,
      version: `v${suite.installedVersion || suite.version}`,
      entry: suite.hasWebui ? t('confirm.uninstallEntryWebui') : '',
    });
    // A custom scene its extension can delete offers 仅卸载 and 卸载并删除; any other, the plain confirmation.
    const mode: UninstallMode | null = isDeletable(suite)
      ? await askUninstall(description)
      : (await confirm({
        title: t('confirm.uninstallTitle'),
        description,
        confirmText: t('confirm.uninstallConfirm'),
        variant: 'danger',
      })) ? 'uninstall' : null;
    if (mode === null) return;
    if (mode === 'delete') {
      await runUninstallDelete(suite);
      return;
    }
    if (drawerSuiteId === suite.id) setDrawer(null);
    const progress = createOperation('uninstall', suite.id, name, suite.installedVersion);
    startOperation(progress);
    try {
      patchOperation(progress.key, (current) => advanceOperation(current, 'removeParts'));
      await hubAPI.uninstall('component', suite.id);
      patchOperation(progress.key, (current) => completeOperation(current));
      toast.success(t('toast.uninstalled', { name }));
    } catch (err) {
      const message = sceneSuiteErrorMessage(err, t('toast.actionFailed'));
      const busy = isBusy(err);
      patchOperation(progress.key, (current) => failOperation(current, message, false, busy));
      if (busy) toast.warning(t('toast.busy', { name }), message);
      else toast.error(t('toast.uninstallFailed', { name }), message);
    } finally {
      await finished();
    }
  }, [askUninstall, confirm, drawerSuiteId, finished, patchOperation, runUninstallDelete, setDrawer, startOperation, t, toast, zh]);

  const toggle = useCallback(async (suite: HubSceneSuite) => {
    const name = displayName(suite, zh);
    const enabling = suite.enabled === false;
    if (!enabling) {
      const ok = await confirm({
        title: t('confirm.disableTitle'),
        description: t('confirm.disableBody', { name, entry: suite.hasWebui ? t('confirm.disableEntryWebui') : '' }),
        confirmText: t('confirm.disableConfirm'),
        variant: 'warning',
      });
      if (!ok) return;
    }
    setBusyId(suite.id);
    try {
      await sceneSuitesAPI.setEnabled(suite.id, enabling);
      toast.success(enabling ? t('toast.enabled', { name }) : t('toast.disabled', { name }));
    } catch (err) {
      toast.error(t('toast.actionFailed'), sceneSuiteErrorMessage(err, t('toast.actionFailed')));
    } finally {
      setBusyId(null);
      await finished();
    }
  }, [confirm, finished, t, toast, zh]);

  const use = useCallback(async (suite: HubSceneSuite) => {
    try {
      await openSceneForUse(suite, navigate);
    } catch (err) {
      toast.error(t('toast.useFailed'), sceneSuiteErrorMessage(err, t('toast.useFailed')));
    }
  }, [navigate, t, toast]);

  // A scene that opens now (switched on, configured, its workspace open) opens in a browser tab of its
  // own from its card or its row (utils/standaloneScene). The layout's sidebar lists no scene here.
  const openInTabHref = useCallback((suite: HubSceneSuite): string | undefined => {
    if (!opensInTab(suite)) return undefined;
    const workspace = sceneWorkspaces.find((item) => item.id === suite.workspaceId);
    return workspace && isOpenSceneWorkspace(workspace) ? standaloneSceneHref(workspace.route) : undefined;
  }, [sceneWorkspaces]);

  const showProgress = useCallback((suiteId: string) => {
    setOperations((current) => current.map((item) => (item.suiteId === suiteId ? { ...item, visible: true } : item)));
  }, []);

  const handlers: SceneItemHandlers = useMemo(() => ({
    onOpen: (suite, tab) => {
      if (!canOpenDetail(suite)) return;
      if (tab === 'workbench') setDrawer(suite.id, 'workbench');
      else if (tab === 'versions') setDrawer(suite.id, 'detail', 'versions');
      else setDrawer(suite.id, 'detail');
    },
    onPrimary: (action: PrimaryAction, suite) => {
      if (action === 'install' || action === 'completeInstall') void runInstall(suite);
      else if (action === 'configure') setDrawer(suite.id, 'workbench');
      else if (action === 'viewProgress') showProgress(suite.id);
    },
    onToggle: (suite) => { void toggle(suite); },
    onUninstall: (suite) => { void runUninstall(suite); },
    onDelete: (suite) => { void runDelete(suite); },
    onGroup: (suite) => { setGroupError(null); setGroupDialog({ mode: 'move', suiteId: suite.id }); },
  }), [runDelete, runInstall, runUninstall, setDrawer, showProgress, toggle]);

  const groupAction = useCallback(async (run: () => Promise<{ data: SceneGroups }>) => {
    setGroupBusy(true);
    setGroupError(null);
    try {
      const { data } = await run();
      setGroups(data);
      setGroupDialog(null);
    } catch (err) {
      const message = sceneSuiteErrorMessage(err, t('toast.groupFailed'));
      if (groupDialog) setGroupError(message);
      else toast.error(t('toast.groupFailed'), message);
    } finally {
      setGroupBusy(false);
    }
  }, [groupDialog, t, toast]);

  const onDragStart = (event: DragEvent, suite: HubSceneSuite) => {
    event.dataTransfer.setData(SCENE_DRAG_TYPE, suite.id);
    event.dataTransfer.effectAllowed = 'move';
  };

  const resetFilters = () => { setFilters(DEFAULT_FILTERS); setPage(1); };
  const hasFilters = filters.query.trim() !== '' || filters.install.length > 0 || filters.enable.length > 0 || filters.group !== 'all' || filters.source !== 'all';

  // On a wide screen the page is at least as tall as its pane (the viewport under the header, less
  // the pane's padding), so that the groups column reaches down to its foot: the account menu.
  return (
    <div className="flex h-full min-h-0 flex-col lg:min-h-[calc(100dvh-6.5rem)]">
      {protectedUpdate.dialog}
      <div className="flex items-start gap-3 px-1 pb-4">
        <Layers className="mt-1 h-8 w-8 text-red-600" aria-hidden="true" />
        <div>
          <h1 className="text-xl font-bold text-gray-900">{t('title')}</h1>
          <p className="mt-0.5 text-sm text-gray-500">{t('subtitle')}</p>
          {suites.some((suite) => canPin(suite) || isPinned(suite)) && (
            <p className="mt-1 flex items-center gap-1 text-xs text-gray-400">
              <Pin className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
              {t('pinHint')}
            </p>
          )}
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-3 border-b border-gray-100 pb-3">
        <div className="relative w-full sm:w-64">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-gray-400" aria-hidden="true" />
          <input
            value={filters.query}
            onChange={(event) => updateFilters({ query: event.target.value })}
            placeholder={t('searchPlaceholder')}
            aria-label={t('searchPlaceholder')}
            className="w-full rounded-lg border border-gray-200 bg-white py-1.5 pl-9 pr-3 text-sm focus:border-slate-400 focus:outline-none focus:ring-1 focus:ring-slate-300"
          />
        </div>
        <div role="group" aria-label={t('source.all')} className="inline-flex rounded-lg border border-gray-200 bg-white p-0.5">
          {(['all', 'builtin', 'custom'] as SourceFilter[]).map((source) => (
            <button
              key={source}
              type="button"
              aria-pressed={filters.source === source}
              onClick={() => updateFilters({ source })}
              className={`rounded-md px-2.5 py-1 text-sm ${filters.source === source ? 'bg-gray-900 font-semibold text-white' : 'text-gray-600 hover:bg-gray-50'}`}
            >
              {t(`source.${source}`)}
              <span className={`ml-1.5 rounded px-1 text-xs ${filters.source === source ? 'bg-white/20' : 'bg-gray-100 text-gray-500'}`}>{counts[source]}</span>
            </button>
          ))}
        </div>
        <div className="ml-auto flex items-center gap-2">
          <PluginViewToggle value={view} onChange={setView} />
          <button
            type="button"
            aria-label={t('refresh')}
            title={t('refresh')}
            // The workspaces too: which scenes open in a tab of their own comes from them.
            onClick={() => { void refetch(); void loadGroups(); void refetchWorkspaces({ silent: true }); }}
            className="rounded-lg border border-gray-200 bg-white p-2 text-gray-600 hover:bg-gray-50"
          >
            <RefreshCw className="h-4 w-4" aria-hidden="true" />
          </button>
          <ExtensionSlot name="sceneSuites.createAction" context={{ refresh: finished }} />
        </div>
      </div>

      <div className="flex min-h-0 flex-1 flex-col gap-4 pt-4 md:flex-row">
        <div className="flex w-full shrink-0 flex-col md:w-52">
          <SceneGroupsPanel
            groups={groups}
            counts={groupTotals}
            selection={filters.group}
            onSelect={(group) => updateFilters({ group })}
            onCreate={() => { setGroupError(null); setGroupDialog({ mode: 'create' }); }}
            onRename={(groupId) => { setGroupError(null); setGroupDialog({ mode: 'rename', groupId }); }}
            onDelete={(groupId) => {
              const name = groups.groups.find((group) => group.id === groupId)?.name ?? '';
              void confirm({ title: t('groups.deleteConfirmTitle'), description: t('groups.deleteConfirm', { name }), variant: 'danger' })
                .then((ok) => {
                  if (!ok) return;
                  if (filters.group === groupId) updateFilters({ group: 'all' });
                  void groupAction(() => sceneSuitesAPI.deleteGroup(groupId));
                });
            }}
            onMoveScene={(suiteId, groupId) => { void groupAction(() => sceneSuitesAPI.moveToGroup(suiteId, groupId)); }}
            onReorder={(ids) => { void groupAction(() => sceneSuitesAPI.reorderGroups(ids)); }}
          />
          {/* Kept in sight at the bottom while the cards scroll; a narrow screen has the sidebar's drawer. */}
          {accountSlot && <div ref={accountSlot} data-layout-account-slot className="sticky bottom-0 mt-auto hidden bg-ui-canvas lg:block" />}
        </div>

        <div className="min-w-0 flex-1">
          <div className="mb-3 flex items-center gap-2">
            <FilterMenu
              label={t('filters.install')}
              options={[{ value: 'installed', label: t('filters.installed') }, { value: 'notInstalled', label: t('filters.notInstalled') }]}
              selected={filters.install}
              onChange={(install) => updateFilters({ install })}
            />
            <FilterMenu
              label={t('filters.enable')}
              options={[{ value: 'enabled', label: t('filters.enabled') }, { value: 'disabled', label: t('filters.disabled') }]}
              selected={filters.enable}
              onChange={(enable) => updateFilters({ enable })}
            />
            {hasFilters && (
              <button type="button" onClick={resetFilters} className="text-xs text-gray-500 hover:text-gray-800">{t('filters.reset')}</button>
            )}
          </div>

          {loading && suites.length === 0 ? (
            <div className="flex items-center gap-2 py-10 text-sm text-gray-500"><Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" /></div>
          ) : error && suites.length === 0 ? (
            <div className="flex flex-col items-center gap-3 rounded-xl border border-red-200 bg-red-50 py-10 text-sm text-red-700">
              <span className="flex items-center gap-2"><AlertCircle className="h-4 w-4" aria-hidden="true" />{t('empty.loadFailed')}：{error}</span>
              <button type="button" onClick={() => void refetch()} className="rounded-lg border border-red-200 bg-white px-3 py-1.5 text-red-700 hover:bg-red-50">{t('empty.retry')}</button>
            </div>
          ) : suites.length === 0 ? (
            <p className="py-10 text-center text-sm text-gray-500">{t('empty.none')}</p>
          ) : filtered.length === 0 ? (
            <div className="flex flex-col items-center gap-3 py-10 text-sm text-gray-500">
              {t('empty.noMatch')}
              <button type="button" onClick={resetFilters} className="rounded-lg border border-gray-200 px-3 py-1.5 text-gray-700 hover:bg-gray-50">{t('filters.reset')}</button>
            </div>
          ) : view === 'list' ? (
            <SceneTable suites={visible} running={running} busyId={busyId} zh={zh} handlers={handlers} openInTabHref={openInTabHref} />
          ) : (
            <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
              {visible.map((suite) => (
                <SceneCard
                  key={suite.id}
                  suite={suite}
                  running={running(suite.id)}
                  busy={busyId === suite.id}
                  zh={zh}
                  handlers={handlers}
                  openInTabHref={openInTabHref(suite)}
                  draggable
                  onDragStart={onDragStart}
                />
              ))}
            </div>
          )}

          {filtered.length > 0 && (
            <div className="mt-4 flex flex-wrap items-center justify-end gap-3 rounded-xl border border-gray-200 bg-white px-4 py-3 text-sm text-gray-600">
              <span>{t('pagination.summary', { total: filtered.length, page: Math.min(page, pages), pages })}</span>
              <label className="flex items-center gap-1.5">
                {t('pagination.perPage')}
                <select
                  value={pageSize}
                  onChange={(event) => { setPageSize(Number(event.target.value)); setPage(1); }}
                  className="rounded-md border border-gray-200 px-2 py-1 text-sm"
                >
                  {PAGE_SIZE_OPTIONS.map((size) => <option key={size} value={size}>{size}</option>)}
                </select>
                {t('pagination.unit')}
              </label>
              <button type="button" disabled={page <= 1} onClick={() => setPage((current) => Math.max(1, current - 1))} className="rounded-md border border-gray-200 px-3 py-1 disabled:opacity-40">{t('pagination.prev')}</button>
              <button type="button" disabled={page >= pages} onClick={() => setPage((current) => Math.min(pages, current + 1))} className="rounded-md border border-gray-200 px-3 py-1 disabled:opacity-40">{t('pagination.next')}</button>
            </div>
          )}
        </div>
      </div>

      {drawerSuite && canOpenDetail(drawerSuite) && (
        <SceneDrawer
          // One drawer per scene: its Rex conversation and forms never carry over to another scene.
          key={drawerSuite.id}
          suite={drawerSuite}
          zh={zh}
          tab={drawerTab}
          detailTab={detailTab}
          running={running(drawerSuite.id)}
          onTabChange={(tab) => setDrawer(drawerSuite.id, tab, detailTab)}
          onDetailTabChange={(tab) => setDrawer(drawerSuite.id, 'detail', tab)}
          onClose={() => setDrawer(null)}
          onInstall={(suite) => void runInstall(suite)}
          onUpdate={(suite) => void runUpdate(suite)}
          onUse={(suite) => void use(suite)}
          onChanged={() => void refetch({ silent: true })}
        />
      )}

      {groupDialog && (
        <GroupDialog
          state={groupDialog}
          groups={groups}
          suites={suites}
          zh={zh}
          busy={groupBusy}
          error={groupError}
          onClose={() => setGroupDialog(null)}
          onCreate={(name, first) => void groupAction(() => sceneSuitesAPI.createGroup(name, first))}
          onRename={(groupId, name) => void groupAction(() => sceneSuitesAPI.renameGroup(groupId, name))}
          onMove={(suiteId, groupId) => void groupAction(() => sceneSuitesAPI.moveToGroup(suiteId, groupId))}
          onSwitchToCreate={(suiteId) => { setGroupError(null); setGroupDialog({ mode: 'create', firstSuiteId: suiteId }); }}
        />
      )}

      <OperationDock
        operations={operations}
        onHide={(key) => patchOperation(key, (current) => ({ ...current, visible: false }))}
        onRetry={(progress) => {
          const suite = suites.find((item) => item.id === progress.suiteId);
          if (!suite) return;
          // A removal is retried from the step that failed: once its uninstall is done, only the delete.
          const failedStep = progress.steps.find((step) => step.status === 'failed')?.id;
          if (progress.kind === 'install') void runInstall(suite);
          else if (progress.kind === 'update') void runUpdate(suite);
          else if (progress.kind === 'delete' || failedStep === 'deletePackage') void runDelete(suite);
          else if (isInstalled(suite)) void runUninstall(suite);
        }}
      />

      {uninstallAsk && (
        <UninstallDialog
          description={uninstallAsk.description}
          onCancel={() => answerUninstall(null)}
          onConfirm={(mode) => answerUninstall(mode)}
        />
      )}
    </div>
  );
}
