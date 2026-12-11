import { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import {
  Archive,
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  CheckCircle,
  ChevronDown,
  ChevronRight,
  ChevronUp,
  Download,
  FileText,
  Folder,
  FolderOpen,
  GitBranch,
  Info,
  Loader2,
  RefreshCw,
  Search,
  Shield,
  Table2,
  Trash2,
  Users,
  X,
} from 'lucide-react';
import PageHeader from '@/components/common/PageHeader';
import LoadingSpinner from '@/components/common/LoadingSpinner';
import { useProtectedHubUpdate } from '@/components/hub/useProtectedHubUpdate';
import { useToast } from '@/components/common/Toast';
import { extractErrorMessage } from '@/utils/error';
import SuiteInstallProgressPanel, {
  applySuiteInstallProgressEvent,
  createSuiteInstallProgressState,
  failSuiteInstallProgress,
  type SuiteInstallProgressState,
} from '@/components/hub/SuiteInstallProgressPanel';
import {
  hubAPI,
  HubCatalogEntry,
  type HubCatalogFacets,
  HubFileContent,
  HubFileNode,
  HubInstallProgressEvent,
  HubManifest,
  HubPluginType,
} from '@/api/hub';
import type { WorkflowJSON } from '@/api/workflow';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import { getCatalogDescription } from '@/utils/mcpCatalog';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import { useProductName } from '@/contexts/ProductNameContext';
import { useAuth } from '@/contexts/AuthContext';
import { ReaHubActions, ReaStateBadge } from '@/features/rea/ReaHub';
import { requestConfirm } from '@/components/common/ConfirmDialog';
import { pluginAccessAPI, type Grant, type UserGroup } from '@/api/pluginAccess';
import { usePluginAccessStatus } from '@/hooks/usePluginAccessStatus';
import RequestUseDialog from '@/components/pluginAccess/RequestUseDialog';
import InstallScopeDialog, { type InstallAccessChoice } from '@/components/pluginAccess/InstallScopeDialog';
import BatchAccessDialog from '@/components/pluginAccess/BatchAccessDialog';
import PluginDrawer, { type DrawerTab } from '@/components/pluginAccess/PluginDrawer';
import PluginRowActions from '@/components/pluginAccess/RowActions';
import { startPluginUse } from '@/components/pluginAccess/startUse';
import { MyAccess, NEUTRAL_SQUARE, OwnershipBadge, SQUARE, ScopeSummary } from '@/components/pluginAccess/AccessBadges';
import {
  BTN,
  BTN_XS,
  BTN_XS_DANGER,
  BTN_XS_GHOST,
  BTN_XS_PRIMARY,
  INPUT,
} from '@/components/pluginAccess/styles';

type ViewMode = 'table' | 'tree';

const FlowCanvas = lazy(() => import('@/pages/WorkflowDetail/FlowCanvas'));
const HUB_LOADING_DELAY_MS = 180;

interface HubTaxonomyCategory {
  id: string;
  name: string;
  nameCn?: string;
  description?: string;
}

interface HubTaxonomyLabel {
  name?: string;
  nameCn?: string;
}

interface HubTaxonomyResponse {
  categories?: HubTaxonomyCategory[];
  tags?: string[];
  tagLabels?: Record<string, HubTaxonomyLabel>;
  useCases?: string[];
  useCaseLabels?: Record<string, HubTaxonomyLabel>;
  counts?: {
    type?: Record<string, number>;
    category?: Record<string, number>;
    tags?: Record<string, number>;
    useCases?: Record<string, number>;
    state?: Record<string, number>;
  };
}

const TYPE_LABEL: Record<HubPluginType, string> = {
  skill: 'Skill',
  agent: 'Agent',
  tool: 'Tool',
  device: 'Device',
  workflow: 'Workflow',
  webui: 'WebUI',
  component: 'Scenario Suite',
};

const TYPE_LABEL_CN: Record<HubPluginType, string> = {
  skill: 'Skill',
  agent: 'Agent',
  tool: 'Tool',
  device: '设备',
  workflow: 'Workflow',
  webui: 'WebUI',
  component: '场景套件',
};

const HUB_PLUGIN_TYPES: HubPluginType[] = ['skill', 'agent', 'tool', 'device', 'workflow', 'webui', 'component'];

function normalizePluginType(value: string | null): HubPluginType | '' {
  if (HUB_PLUGIN_TYPES.includes(value as HubPluginType)) {
    return value as HubPluginType;
  }
  return '';
}

function formatPluginTypeLabel(type: HubPluginType, language: string): string {
  if (language.toLowerCase().startsWith('zh')) {
    return TYPE_LABEL_CN[type] ?? TYPE_LABEL[type];
  }
  return TYPE_LABEL[type];
}

const HUB_TEXT = {
  zh: {
    description: '浏览打包的本地插件广场，并安装到本机插件目录。',
    treeView: '目录视图',
    tableView: '表格视图',
    refresh: '刷新',
    type: '类型',
    category: '分类',
    useCase: '使用场景',
    status: '状态',
    action: '操作',
    all: '全部',
    searchPlaceholder: '搜索插件名称、描述、Tag、使用场景',
    collapseFilters: '收起筛选',
    expandFilters: '展开筛选',
    moreFilters: '更多筛选',
    clear: '清空',
    showing: '显示',
    of: '共',
    plugins: '个插件',
    perPage: '每页',
    previous: '上一页',
    next: '下一页',
    name: '名称',
    noMatches: '没有匹配的插件',
    parseWorkflowFailed: 'workflow.json 解析失败',
    readWorkflowFailed: '无法读取 workflow.json',
    suiteInstallTitle: '场景套件安装进度',
    suiteInstallRunning: '正在安装',
    suiteInstallCompleted: '安装完成',
    suiteInstallFailed: '安装失败',
    suiteInstallProgress: '安装进度',
    suiteInstallDismiss: '关闭',
    refreshFailed: '刷新 Hub 失败',
    refreshReloadFailed: 'Hub 刷新已完成，但列表重载失败',
    actionRefreshFailed: '操作已完成，但刷新 Hub 列表失败',
    actionFailed: { install: '安装失败', update: '更新失败', uninstall: '卸载失败' },
    unknownError: '未知错误',
    suiteItemStatuses: {
      pending: '等待中',
      installing: '安装中',
      installed: '已安装',
      skipped: '已跳过',
      failed: '失败',
      completed: '已完成',
    },
    tabs: { overview: '概览', flow: '流程图', files: '文件', deps: '依赖', permissions: '权限', versions: '版本' },
    id: 'ID',
    manifest: 'Manifest',
    trust: '信任等级',
    workflowDiagram: 'Workflow 可视化流程图',
    selectFile: '点击左侧文件查看详情',
    actions: { install: '安装', repair: '补全安装', update: '更新', uninstall: '卸载' },
    guidedInstallHint: '点击安装后，Rex 会在新会话中完成安装与验证。',
    states: {
      available: '可安装',
      installed: '已安装',
      partial: '待补全',
      updateAvailable: '可更新',
      incompatible: '不兼容',
      broken: '异常',
      localOnly: '仅本地',
    },
    access: {
      level: '权限',
      ownership: '归属',
      official: '官方',
      personal: '个人插件',
      subject: '授权对象',
      levels: { view: '可见', use: '可使用', edit: '可编辑' },
      plugin: '插件',
      version: '版本',
      selectPage: '全选本页',
      select: '选择',
      // 已选 <b>N</b> 个插件
      selectedBefore: '已选',
      selectedAfter: '个插件',
      batchCount: (label: string, count: number) => (count ? `${label}（${count}）` : label),
      batchAccess: '批量编辑权限',
      batchRevoke: '批量撤销',
      batchInstall: '批量安装',
      batchUpdate: '批量更新',
      batchUninstall: '批量卸载',
      clearSelection: '清空选择',
      batchNoneInstall: '所选插件中暂无可安装/待补全官方项',
      batchNoneUpdate: '所选插件中暂无可更新官方项',
      batchNoneUninstall: '所选插件中暂无可卸载官方项',
      batchNothing: '选中的插件里没有能执行这一步的',
      batchConfirmUninstall: (count: number) => `确定卸载选中的 ${count} 个插件？卸载后它们的开放范围一并清除。`,
      batchDone: (done: number, failed: number) => (failed ? `${done} 个完成，${failed} 个失败` : `${done} 个完成`),
      batchProtected: '有本地改动，要单独更新',
      many: (count: number) => `${count} 个插件`,
    },
  },
  en: {
    description: 'Browse bundled Hub plugins and install them into the local plugin directory.',
    treeView: 'Directory View',
    tableView: 'Table View',
    refresh: 'Refresh',
    type: 'Type',
    category: 'Category',
    useCase: 'Use Case',
    status: 'Status',
    action: 'Action',
    all: 'All',
    searchPlaceholder: 'Search plugin name, description, tag, use case',
    collapseFilters: 'Collapse filters',
    expandFilters: 'Expand filters',
    moreFilters: 'More filters',
    clear: 'Clear',
    showing: 'Showing',
    of: 'of',
    plugins: 'plugins',
    perPage: 'Per page',
    previous: 'Previous',
    next: 'Next',
    name: 'Name',
    noMatches: 'No matching plugins',
    parseWorkflowFailed: 'Failed to parse workflow.json',
    readWorkflowFailed: 'Failed to read workflow.json',
    suiteInstallTitle: 'Scenario suite install progress',
    suiteInstallRunning: 'Installing',
    suiteInstallCompleted: 'Installed',
    suiteInstallFailed: 'Install failed',
    suiteInstallProgress: 'Progress',
    suiteInstallDismiss: 'Close',
    refreshFailed: 'Hub refresh failed',
    refreshReloadFailed: 'Hub refresh completed, but catalog reload failed',
    actionRefreshFailed: 'Action completed, but Hub reload failed',
    actionFailed: { install: 'Install failed', update: 'Update failed', uninstall: 'Uninstall failed' },
    unknownError: 'Unknown error',
    suiteItemStatuses: {
      pending: 'Pending',
      installing: 'Installing',
      installed: 'Installed',
      skipped: 'Skipped',
      failed: 'Failed',
      completed: 'Completed',
    },
    tabs: { overview: 'Overview', flow: 'Flow', files: 'Files', deps: 'Dependencies', permissions: 'Permissions', versions: 'Versions' },
    id: 'ID',
    manifest: 'Manifest',
    trust: 'Trust',
    workflowDiagram: 'Workflow diagram',
    selectFile: 'Select a file on the left to preview it',
    actions: { install: 'Install', repair: 'Complete installation', update: 'Update', uninstall: 'Uninstall' },
    guidedInstallHint: 'Install opens a new session where Rex installs and verifies it.',
    states: {
      available: 'Available',
      installed: 'Installed',
      partial: 'Incomplete',
      updateAvailable: 'Update available',
      incompatible: 'Incompatible',
      broken: 'Broken',
      localOnly: 'Local only',
    },
    access: {
      level: 'Access',
      ownership: 'Ownership',
      official: 'Official',
      personal: 'Personal',
      subject: 'Granted to',
      levels: { view: 'Can see', use: 'Can use', edit: 'Can edit' },
      plugin: 'Plugin',
      version: 'Version',
      selectPage: 'Select this page',
      select: 'Select',
      selectedBefore: '',
      selectedAfter: 'selected',
      batchCount: (label: string, count: number) => (count ? `${label} (${count})` : label),
      batchAccess: 'Change access',
      batchRevoke: 'Revoke',
      batchInstall: 'Install',
      batchUpdate: 'Update',
      batchUninstall: 'Uninstall',
      clearSelection: 'Clear selection',
      batchNoneInstall: 'None of the selected official plugins can be installed or completed',
      batchNoneUpdate: 'None of the selected official plugins has an update',
      batchNoneUninstall: 'None of the selected official plugins can be uninstalled',
      batchNothing: 'None of the selected plugins can do this',
      batchConfirmUninstall: (count: number) => `Uninstall the ${count} selected plugins? Who could use them is cleared too.`,
      batchDone: (done: number, failed: number) => (failed ? `${done} done, ${failed} failed` : `${done} done`),
      batchProtected: 'Has local changes: update it on its own',
      many: (count: number) => `${count} plugins`,
    },
  },
};

type HubText = typeof HUB_TEXT.zh;

function formatTaxonomyLabel(id: string, labels?: Record<string, HubTaxonomyLabel>, language = 'zh-CN') {
  const label = labels?.[id];
  if (!label) return id;
  const nameCn = label.nameCn?.trim();
  const name = label.name?.trim();
  return language.toLowerCase().startsWith('zh') ? (nameCn || name || id) : (name || nameCn || id);
}

function getHubDescription(entry: Pick<HubCatalogEntry, 'description' | 'descriptionCn'>, language: string) {
  return getCatalogDescription(
    { description: entry.description, descriptionCn: entry.descriptionCn },
    language,
  );
}

function getHubName(entry: Pick<HubCatalogEntry, 'id' | 'name' | 'nameCn'>, language: string) {
  const name = entry.name?.trim();
  const nameCn = entry.nameCn?.trim();
  return language.toLowerCase().startsWith('zh') ? (nameCn || name || entry.id) : (name || nameCn || entry.id);
}

const EMPTY_HUB_FACETS: HubCatalogFacets = {
  type: {},
  category: {},
  tags: {},
  useCases: {},
  state: {},
  trust: {},
  riskLevel: {},
  access: {},
};

export default function HubPage() {
  const { i18n } = useTranslation();
  // The plugin rules' shared words (levels, ownership); only read when the rules are on.
  const { t: accessT } = useTranslation('pluginAccess', { useSuspense: false });
  const { user } = useAuth();
  const { productName } = useProductName();
  const toast = useToast();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const accessStatus = usePluginAccessStatus();
  const accessOn = Boolean(accessStatus?.enabled);
  const accessAdmin = accessOn && Boolean(accessStatus?.isAdmin);
  const text = i18n.language.toLowerCase().startsWith('zh') ? HUB_TEXT.zh : HUB_TEXT.en;
  const hubTitle = `${productName} Hub`;
  const hubDescription = i18n.language.toLowerCase().startsWith('zh')
    ? `浏览随 ${productName} 打包的本地插件广场，并安装到本机插件目录。`
    : `Browse bundled ${hubTitle} plugins and install them into the local plugin directory.`;
  const urlPluginId = searchParams.get('plugin') || searchParams.get('id') || '';
  const urlType = normalizePluginType(searchParams.get('type'));
  const [catalogItems, setCatalogItems] = useState<HubCatalogEntry[]>([]);
  const [treeItems, setTreeItems] = useState<HubCatalogEntry[]>([]);
  const [loading, setLoading] = useState(true);
  const [treeLoading, setTreeLoading] = useState(false);
  const [catalogError, setCatalogError] = useState<string | null>(null);
  const [treeError, setTreeError] = useState<string | null>(null);
  const [hasLoadedCatalog, setHasLoadedCatalog] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [query, setQuery] = useState(searchParams.get('q') || urlPluginId);
  const [typeFilter, setTypeFilter] = useState<HubPluginType | ''>(urlType);
  const [stateFilter, setStateFilter] = useState(searchParams.get('state') || '');
  const [tagFilter, setTagFilter] = useState('');
  const [useCaseFilter, setUseCaseFilter] = useState('');
  // The plugin rules' filters and sort (only sent while the rules are on).
  const [levelFilter, setLevelFilter] = useState('');
  const [ownershipFilter, setOwnershipFilter] = useState('');
  const [subjectFilter, setSubjectFilter] = useState('');
  const [sortKey, setSortKey] = useState<'' | 'state' | 'level'>('');
  const [sortOrder, setSortOrder] = useState<'asc' | 'desc'>('asc');
  const [checked, setChecked] = useState<Map<string, HubCatalogEntry>>(new Map());
  // With the plugin rules on, every row opens the prototype's drawer (on its 访问授权 tab from 授权 / 共享).
  const [drawer, setDrawer] = useState<{ entry: HubCatalogEntry; tab?: DrawerTab } | null>(null);
  const [requestTarget, setRequestTarget] = useState<HubCatalogEntry | null>(null);
  // 批量编辑权限 opens the batch dialog on 开放, 批量撤销 on 撤销授权.
  const [batchAccessAction, setBatchAccessAction] = useState<'open' | 'revoke' | null>(null);
  const [installAsk, setInstallAsk] = useState<{
    entry: { type: HubPluginType; name: string; risk?: string };
    resolve: (choice: InstallAccessChoice | null) => void;
  } | null>(null);
  const [accessGroups, setAccessGroups] = useState<UserGroup[]>([]);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [viewMode, setViewMode] = useState<ViewMode>('table');
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(25);
  const [selected, setSelected] = useState<HubCatalogEntry | null>(null);
  const [actionId, setActionId] = useState<string | null>(null);
  const [suiteInstallProgress, setSuiteInstallProgress] = useState<SuiteInstallProgressState | null>(null);
  const [taxonomy, setTaxonomy] = useState<HubTaxonomyResponse | null>(null);
  const [totalItems, setTotalItems] = useState(0);
  const [facetCounts, setFacetCounts] = useState<HubCatalogFacets>(EMPTY_HUB_FACETS);
  const catalogRequestIdRef = useRef(0);
  const treeRequestIdRef = useRef(0);
  const debouncedQuery = useDebouncedValue(query, 250);
  // What the plugin rules add to a catalog request: each row's access, personal
  // plugins, and the access filters and sort.
  const accessParams = useMemo(() => (accessOn ? {
    includeLocal: true,
    access: levelFilter || undefined,
    ownership: ownershipFilter || undefined,
    subject: accessAdmin ? (subjectFilter || undefined) : undefined,
    sort: sortKey || undefined,
    order: sortKey ? sortOrder : undefined,
  } : {}), [accessAdmin, accessOn, levelFilter, ownershipFilter, sortKey, sortOrder, subjectFilter]);
  const catalogRequestKey = JSON.stringify([
    query,
    debouncedQuery,
    typeFilter,
    useCaseFilter,
    tagFilter,
    stateFilter,
    page,
    pageSize,
    accessParams,
  ]);
  const treeRequestKey = JSON.stringify([
    query,
    debouncedQuery,
    typeFilter,
    useCaseFilter,
    tagFilter,
    stateFilter,
    accessParams,
  ]);
  const currentCatalogRequestKeyRef = useRef(catalogRequestKey);
  const currentTreeRequestKeyRef = useRef(treeRequestKey);
  currentCatalogRequestKeyRef.current = catalogRequestKey;
  currentTreeRequestKeyRef.current = treeRequestKey;
  const canManageHub = user?.role === 'admin';
  const protectedUpdate = useProtectedHubUpdate();

  const fetchCatalog = useCallback(async (silent = false, propagateError = false) => {
    const requestKey = catalogRequestKey;
    if (requestKey !== currentCatalogRequestKeyRef.current) return null;
    const requestId = ++catalogRequestIdRef.current;
    const isCurrentRequest = () => (
      requestId === catalogRequestIdRef.current
      && requestKey === currentCatalogRequestKeyRef.current
    );
    try {
      if (!silent) setLoading(true);
      setCatalogError(null);
      const res = await hubAPI.catalogPage({
        q: debouncedQuery.trim() || undefined,
        type: typeFilter || undefined,
        useCases: useCaseFilter || undefined,
        tags: tagFilter || undefined,
        state: stateFilter || undefined,
        prioritizeInstalled: true,
        offset: (page - 1) * pageSize,
        limit: pageSize,
        ...accessParams,
      });
      if (!isCurrentRequest()) return null;
      const nextItems = Array.isArray(res.data.items) ? res.data.items : [];
      setCatalogItems(nextItems);
      setTotalItems(res.data.total ?? nextItems.length);
      setFacetCounts(res.data.facets ?? EMPTY_HUB_FACETS);
      return nextItems;
    } catch (error) {
      const currentRequest = isCurrentRequest();
      if (currentRequest) {
        setCatalogError(error instanceof Error ? error.message : 'Failed to load Hub catalog');
      }
      if (propagateError && currentRequest) throw error;
      return null;
    } finally {
      if (isCurrentRequest()) {
        setHasLoadedCatalog(true);
        if (!silent) setLoading(false);
      }
    }
  }, [accessParams, catalogRequestKey, debouncedQuery, page, pageSize, stateFilter, tagFilter, typeFilter, useCaseFilter]);

  const fetchTreeCatalog = useCallback(async (silent = false, propagateError = false) => {
    const requestKey = treeRequestKey;
    if (requestKey !== currentTreeRequestKeyRef.current) return;
    const requestId = ++treeRequestIdRef.current;
    const isCurrentRequest = () => (
      requestId === treeRequestIdRef.current
      && requestKey === currentTreeRequestKeyRef.current
    );
    try {
      if (!silent) setTreeLoading(true);
      setTreeError(null);
      const res = await hubAPI.catalog({
        q: debouncedQuery.trim() || undefined,
        type: typeFilter || undefined,
        useCases: useCaseFilter || undefined,
        tags: tagFilter || undefined,
        state: stateFilter || undefined,
        prioritizeInstalled: true,
        ...accessParams,
      });
      if (!isCurrentRequest()) return;
      setTreeItems(Array.isArray(res.data) ? res.data : []);
    } catch (error) {
      const currentRequest = isCurrentRequest();
      if (currentRequest) {
        setTreeError(error instanceof Error ? error.message : 'Failed to load Hub tree');
      }
      if (propagateError && currentRequest) throw error;
    } finally {
      if (isCurrentRequest() && !silent) {
        setTreeLoading(false);
      }
    }
  }, [accessParams, debouncedQuery, stateFilter, tagFilter, treeRequestKey, typeFilter, useCaseFilter]);

  useEffect(() => {
    if (query !== debouncedQuery) return;
    void fetchCatalog();
  }, [debouncedQuery, fetchCatalog, query]);

  useEffect(() => {
    if (viewMode === 'tree' && query === debouncedQuery) {
      void fetchTreeCatalog();
    }
  }, [debouncedQuery, fetchTreeCatalog, query, viewMode]);

  useEffect(() => {
    hubAPI.categories({ includeCounts: false }).then(res => setTaxonomy(res.data as HubTaxonomyResponse)).catch(() => setTaxonomy(null));
  }, []);

  // Admins filter by who a plugin is opened to: they need the groups' names.
  useEffect(() => {
    if (!accessAdmin) return;
    pluginAccessAPI.groups().then(res => setAccessGroups(res.data)).catch(() => setAccessGroups([]));
  }, [accessAdmin]);

  // A selection belongs to the rows it was made on.
  useEffect(() => {
    setChecked(new Map());
  }, [catalogRequestKey]);

  useEffect(() => {
    if (!urlPluginId || catalogItems.length === 0 || accessStatus === null) return;
    const target = catalogItems.find(item => item.id === urlPluginId && (!urlType || item.type === urlType));
    if (target) {
      if (accessOn) setDrawer({ entry: target });
      else setSelected(target);
      setTypeFilter(target.type);
      setQuery(urlPluginId);
    }
  }, [accessOn, accessStatus, catalogItems, urlPluginId, urlType]);

  const items = catalogItems;

  const useCases = useMemo(
    () => taxonomy?.useCases ?? Array.from(new Set(catalogItems.flatMap(item => item.useCases))).sort(),
    [catalogItems, taxonomy],
  );
  const tags = useMemo(
    () => taxonomy?.tags ?? Array.from(new Set(catalogItems.flatMap(item => item.tags))).sort(),
    [catalogItems, taxonomy],
  );
  const activeFilterCount = [
    typeFilter, useCaseFilter, tagFilter, stateFilter, levelFilter, ownershipFilter, subjectFilter,
  ].filter(Boolean).length;
  const totalPages = Math.max(1, Math.ceil(totalItems / pageSize));
  const currentPage = Math.min(page, totalPages);
  const pagedItems = items;
  const isInitialLoading = loading && !hasLoadedCatalog;
  const visibleCatalogError = viewMode === 'tree' ? (treeError || catalogError) : catalogError;

  useEffect(() => {
    if (page > totalPages) setPage(totalPages);
  }, [page, totalPages]);
  const handleRefresh = async () => {
    setRefreshing(true);
    try {
      await hubAPI.refresh();
    } catch (error) {
      toast.error(
        text.refreshFailed,
        extractErrorMessage(error, text.unknownError),
      );
      setRefreshing(false);
      return;
    }

    try {
      await Promise.all([
        fetchCatalog(true, true),
        viewMode === 'tree' ? fetchTreeCatalog(true, true) : Promise.resolve(),
      ]);
    } catch (error) {
      toast.error(
        text.refreshReloadFailed,
        extractErrorMessage(error, text.unknownError),
      );
    } finally {
      setRefreshing(false);
    }
  };

  const handleSuiteInstallProgress = (progress: HubInstallProgressEvent) => {
    setSuiteInstallProgress(current => applySuiteInstallProgressEvent(current, progress));
  };

  /** Installing with the rules on: who may use it, asked in the same step (null: cancelled). */
  const askInstallScope = (entry: { type: HubPluginType; name: string; risk?: string }) => (
    new Promise<InstallAccessChoice | null>(resolve => setInstallAsk({ entry, resolve }))
  );

  /** A protected install goes through the update route, which keeps no install choice: apply it here. */
  const applyInstallChoice = async (entry: HubCatalogEntry, choice: InstallAccessChoice | null) => {
    if (!choice || choice.access === 'all') return;
    const grants: Grant[] = choice.access === 'groups'
      ? choice.groups.map(id => ({ subject: { kind: 'group', id }, level: 'use' }))
      : choice.access === 'role_member'
        ? [{ subject: { kind: 'role', id: 'member' }, level: 'use' }]
        : [];
    await pluginAccessAPI.setGrants(entry.type, entry.access?.runtimeId ?? entry.id, grants);
  };

  const runAction = async (entry: HubCatalogEntry, action: 'install' | 'update' | 'uninstall') => {
    if (!canManageHub) return;
    // Installed by Rex in a conversation, not by copying files; its own actions handle it.
    if (entry.guidedInstall) return;
    let installChoice: InstallAccessChoice | null = null;
    if (action === 'install' && accessAdmin) {
      installChoice = await askInstallScope({ type: entry.type, name: getHubName(entry, i18n.language), risk: entry.riskLevel });
      if (!installChoice) return;
    }
    const key = `${entry.type}:${entry.id}:${action}`;
    setActionId(key);
    try {
      const installPreview = action === 'install' ? (await hubAPI.previewUpdate(entry.type, entry.id)).data : null;
      if (installPreview?.requiresConfirmation) {
        if (!await protectedUpdate.update(entry.type, entry.id, installPreview)) {
          setActionId(null);
          return;
        }
        await applyInstallChoice(entry, installChoice);
      } else if (action === 'install' && entry.type === 'component') {
        setSuiteInstallProgress(createSuiteInstallProgressState(entry));
        if (installChoice) await hubAPI.installStream(entry.type, entry.id, handleSuiteInstallProgress, 'global', installChoice);
        else await hubAPI.installStream(entry.type, entry.id, handleSuiteInstallProgress);
      } else if (action === 'install') {
        if (installChoice) await hubAPI.install(entry.type, entry.id, 'global', installChoice);
        else await hubAPI.install(entry.type, entry.id);
      }
      if (action === 'update' && !await protectedUpdate.update(entry.type, entry.id)) {
        setActionId(null);
        return;
      }
      if (action === 'uninstall') await hubAPI.uninstall(entry.type, entry.id);
    } catch (error) {
      if (action === 'install' && entry.type === 'component') {
        const message = extractErrorMessage(error, text.suiteInstallFailed);
        setSuiteInstallProgress(current => failSuiteInstallProgress(current, entry, message));
      } else {
        toast.error(
          `${text.actionFailed[action]}: ${getHubName(entry, i18n.language)}`,
          extractErrorMessage(error, text.unknownError),
        );
      }
      setActionId(null);
      return;
    }

    try {
      const [, , refreshedEntry] = await Promise.all([
        fetchCatalog(true, true),
        viewMode === 'tree' ? fetchTreeCatalog(true, true) : Promise.resolve(),
        hubAPI.catalog({ q: entry.id, type: entry.type }).then(res => (
          (Array.isArray(res.data) ? res.data : []).find(item => (
            item.type === entry.type && item.id === entry.id
          )) ?? null
        )),
      ]);
      setSelected(current => (
        current?.type === entry.type && current?.id === entry.id ? refreshedEntry : current
      ));
      setDrawer(current => (
        current && current.entry.type === entry.type && current.entry.id === entry.id && refreshedEntry
          ? { ...current, entry: refreshedEntry }
          : current
      ));
    } catch (error) {
      toast.error(
        `${text.actionRefreshFailed}: ${getHubName(entry, i18n.language)}`,
        extractErrorMessage(error, text.unknownError),
      );
    } finally {
      setActionId(null);
    }
  };

  const resetFacetFilters = () => {
    setTypeFilter('');
    setUseCaseFilter('');
    setTagFilter('');
    setStateFilter('');
    setLevelFilter('');
    setOwnershipFilter('');
    setSubjectFilter('');
    setPage(1);
  };

  /** 状态 / 权限 headers: ascending, descending, then back to the default order. */
  const cycleSort = (key: 'state' | 'level') => {
    if (sortKey !== key) {
      setSortKey(key);
      setSortOrder('asc');
    } else if (sortOrder === 'asc') {
      setSortOrder('desc');
    } else {
      setSortKey('');
    }
    setPage(1);
  };

  const entryKey = (entry: HubCatalogEntry) => `${entry.type}:${entry.id}`;
  const toggleChecked = (entry: HubCatalogEntry) => {
    setChecked(current => {
      const next = new Map(current);
      if (next.has(entryKey(entry))) next.delete(entryKey(entry));
      else next.set(entryKey(entry), entry);
      return next;
    });
  };
  const togglePage = (all: boolean) => {
    setChecked(all ? new Map(pagedItems.map(entry => [entryKey(entry), entry])) : new Map());
  };

  /**
   * With the plugin rules on, every row (personal ones too) opens the drawer.
   * Without them a personal plugin is not in the hub's files: it opens on its own page.
   */
  const openEntry = (entry: HubCatalogEntry, tab?: DrawerTab) => {
    if (accessOn) {
      setDrawer({ entry, tab });
      return;
    }
    if (entry.source !== 'local') {
      setSelected(entry);
      return;
    }
    if (entry.type === 'workflow') navigate(`/workflows/${encodeURIComponent(entry.id)}`);
    else if (entry.type === 'agent') navigate('/agents');
    else if (entry.type === 'skill') navigate('/skills');
  };

  /** 去使用: a new Rex conversation with the plugin named in its message box. */
  const goUseEntry = (entry: HubCatalogEntry) => {
    const name = getHubName(entry, i18n.language);
    startPluginUse({ type: entry.type, id: entry.access?.runtimeId ?? entry.id, name }, accessT, navigate)
      .then(() => toast.success(accessT('use.toast', { name })))
      .catch(error => toast.error(accessT('use.failed'), extractErrorMessage(error, text.unknownError)));
  };

  const batchEligible = (entry: HubCatalogEntry, action: 'install' | 'update' | 'uninstall') => {
    if (entry.guidedInstall || entry.source === 'local') return false;
    if (entry.access && !entry.access.canManage) return false;
    if (action === 'install') return entry.state === 'available' || entry.state === 'partial';
    if (action === 'update') return entry.state === 'updateAvailable';
    return entry.state === 'installed' && !entry.native;
  };

  /** 批量安装 / 更新 / 卸载: one after another, then one report. */
  const runBatch = async (action: 'install' | 'update' | 'uninstall') => {
    const targets = Array.from(checked.values()).filter(entry => batchEligible(entry, action));
    if (targets.length === 0) {
      toast.error(text.access.batchNothing);
      return;
    }
    let choice: InstallAccessChoice | null = null;
    if (action === 'install') {
      choice = await askInstallScope({
        type: targets.length === 1 ? targets[0].type : 'skill',
        name: targets.length === 1 ? getHubName(targets[0], i18n.language) : text.access.many(targets.length),
        risk: targets.some(entry => entry.riskLevel === 'high' || entry.type === 'device') ? 'high' : undefined,
      });
      if (!choice) return;
    }
    if (action === 'uninstall' && !await requestConfirm({
      description: text.access.batchConfirmUninstall(targets.length),
      variant: 'danger',
    })) return;
    setActionId('batch');
    let done = 0;
    const failures: string[] = [];
    for (const entry of targets) {
      const label = getHubName(entry, i18n.language);
      try {
        if (action === 'install') {
          const plan = (await hubAPI.previewUpdate(entry.type, entry.id)).data;
          if (plan?.requiresConfirmation) {
            failures.push(`${label}: ${text.access.batchProtected}`);
            continue;
          }
          if (entry.type === 'component') {
            await hubAPI.installStream(entry.type, entry.id, () => undefined, 'global', choice ?? undefined);
          } else {
            await hubAPI.install(entry.type, entry.id, 'global', choice ?? undefined);
          }
        } else if (action === 'update') {
          if (!await protectedUpdate.update(entry.type, entry.id)) continue;
        } else {
          await hubAPI.uninstall(entry.type, entry.id);
        }
        done += 1;
      } catch (error) {
        failures.push(`${label}: ${extractErrorMessage(error, text.unknownError)}`);
      }
    }
    setActionId(null);
    setChecked(new Map());
    try {
      await Promise.all([
        fetchCatalog(true, true),
        viewMode === 'tree' ? fetchTreeCatalog(true, true) : Promise.resolve(),
      ]);
    } catch {
      // The report below still says what happened; the list reloads on the next change.
    }
    const summary = text.access.batchDone(done, failures.length);
    if (failures.length) toast.error(summary, failures.slice(0, 5).join('\n'));
    else toast.success(summary);
  };

  const reloadAfterAccessChange = () => {
    void fetchCatalog(true);
    if (viewMode === 'tree') void fetchTreeCatalog(true);
  };

  if (isInitialLoading) {
    return <div className="h-full flex items-center justify-center"><LoadingSpinner delayMs={HUB_LOADING_DELAY_MS} /></div>;
  }

  if (catalogError && catalogItems.length === 0) {
    return (
      <div className="flex h-full items-center justify-center">
        <div className="text-center">
          <p className="mb-4 text-red-600">{catalogError}</p>
          <button
            type="button"
            onClick={() => void fetchCatalog()}
            className="rounded-lg bg-slate-700 px-4 py-2 text-white hover:bg-slate-800"
          >
            Retry
          </button>
        </div>
      </div>
    );
  }

  const typeRow = (
    <FilterRow
      label={text.type}
      soft={accessOn}
      value={typeFilter}
      onChange={value => {
        setTypeFilter(value as HubPluginType | '');
        setPage(1);
      }}
      options={[
        { value: '', label: text.all },
        ...HUB_PLUGIN_TYPES.map(type => ({
          value: type,
          label: formatPluginTypeLabel(type, i18n.language),
          count: facetCounts.type[type] ?? 0,
        })),
      ]}
    />
  );
  const useCaseRow = (
    <FilterRow
      label={text.useCase}
      soft={accessOn}
      value={useCaseFilter}
      onChange={value => {
        setUseCaseFilter(value);
        setPage(1);
      }}
      options={[
        { value: '', label: text.all },
        ...useCases.map(useCase => ({
          value: useCase,
          label: formatTaxonomyLabel(useCase, taxonomy?.useCaseLabels, i18n.language),
          title: useCase,
          count: facetCounts.useCases[useCase] ?? 0,
        })),
      ]}
    />
  );
  const tagRow = (
    <FilterRow
      label="Tag"
      soft={accessOn}
      value={tagFilter}
      onChange={value => {
        setTagFilter(value);
        setPage(1);
      }}
      options={[
        { value: '', label: text.all },
        ...tags.map(tag => ({
          value: tag,
          label: formatTaxonomyLabel(tag, taxonomy?.tagLabels, i18n.language),
          title: tag,
          count: facetCounts.tags[tag] ?? 0,
        })),
      ]}
    />
  );
  // With the plugin rules on, the requirement's order: installed, installable, updatable, incomplete.
  const stateOptions = accessOn
    ? (['installed', 'available', 'updateAvailable', 'partial'] as const)
    : (['available', 'installed', 'partial', 'updateAvailable', 'incompatible'] as const);
  const stateRow = (
    <FilterRow
      label={text.status}
      soft={accessOn}
      value={stateFilter}
      onChange={value => {
        setStateFilter(value);
        setPage(1);
      }}
      options={[
        { value: '', label: text.all },
        ...stateOptions.map(state => ({
          value: state,
          label: text.states[state],
          count: facetCounts.state[state] ?? 0,
        })),
      ]}
    />
  );
  const levelRow = (
    <FilterRow
      label={text.access.level}
      soft={accessOn}
      value={levelFilter}
      onChange={value => {
        setLevelFilter(value);
        setPage(1);
      }}
      options={[
        { value: '', label: text.all },
        ...(['view', 'use', 'edit'] as const).map(level => ({
          value: level,
          label: text.access.levels[level],
          count: facetCounts.access?.[level] ?? 0,
        })),
      ]}
    />
  );
  // The rules' own rows read their words from the rules' namespace: only built while the rules are on.
  const ownershipRow = accessOn && (
    <FilterRow
      label={text.access.ownership}
      soft={accessOn}
      value={ownershipFilter}
      onChange={value => {
        setOwnershipFilter(value);
        setPage(1);
      }}
      options={[
        { value: '', label: text.all },
        { value: 'official', label: accessT('hub.official'), count: facetCounts.ownership?.official ?? 0 },
        { value: 'personal', label: accessT('hub.personal'), count: facetCounts.ownership?.personal ?? 0 },
      ]}
    />
  );
  const subjectRow = accessAdmin && (
    <FilterRow
      label={text.access.subject}
      soft={accessOn}
      value={subjectFilter}
      onChange={value => {
        setSubjectFilter(value);
        setPage(1);
      }}
      options={[
        { value: '', label: text.all },
        ...(['all', 'role:admin', 'role:member'] as const).map(value => ({
          value,
          label: value === 'all' ? accessT('roles.short.all') : accessT(`roles.${value.slice(5)}`),
          icon: <Shield className="h-3 w-3" />,
          count: facetCounts.subjects?.[value] ?? 0,
        })),
        ...accessGroups.map(group => ({
          value: `group:${group.id}`,
          label: group.disabled ? accessT('scope.disabled', { name: group.name }) : group.name,
          title: group.description || group.name,
          icon: <Users className="h-3 w-3" />,
          count: facetCounts.subjects?.[`group:${group.id}`] ?? 0,
        })),
        { value: 'none', label: accessT('hub.notOpened'), count: facetCounts.subjects?.none ?? 0 },
      ]}
    />
  );
  const foldedFilterCount = (accessOn
    ? [ownershipFilter, typeFilter, useCaseFilter, tagFilter]
    : [useCaseFilter, tagFilter, stateFilter]
  ).filter(Boolean).length;

  return (
    <div className="h-full min-h-0 flex flex-col" aria-busy={loading}>
      {protectedUpdate.dialog}
      <PageHeader
        title={accessOn ? accessT('hub.title') : hubTitle}
        description={accessOn ? accessT('hub.description') : hubDescription}
        icon={<Archive className="w-8 h-8" />}
        wrap={accessOn}
        action={
          <div className="flex items-center gap-2">
            <div className="relative w-80 2xl:w-96 max-md:w-full">
              <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-gray-400" />
              <input
                value={query}
                onChange={e => {
                  setQuery(e.target.value);
                  setPage(1);
                }}
                placeholder={accessOn ? accessT('hub.search') : text.searchPlaceholder}
                className="w-full pl-9 pr-3 py-2 border border-gray-300 rounded-lg text-sm outline-none bg-white/90 focus:ring-2 focus:ring-slate-200 focus:border-slate-400"
              />
            </div>
            <button
              onClick={() => setViewMode(viewMode === 'table' ? 'tree' : 'table')}
              className={accessOn ? BTN : 'inline-flex items-center gap-2 px-3 py-2 border border-gray-300 rounded-lg text-sm hover:bg-gray-50'}
            >
              {viewMode === 'table' ? <Folder className="w-4 h-4" /> : <Table2 className="w-4 h-4" />}
              {viewMode === 'table' ? text.treeView : text.tableView}
            </button>
            {canManageHub && (
              <button
                onClick={handleRefresh}
                disabled={refreshing}
                className={accessOn ? BTN : 'inline-flex items-center gap-2 px-3 py-2 border border-gray-300 rounded-lg text-sm hover:bg-gray-50 disabled:opacity-50'}
              >
                <RefreshCw className={`w-4 h-4 ${refreshing ? 'animate-spin' : ''}`} />
                {text.refresh}
              </button>
            )}
          </div>
        }
      />

      <div className="shrink-0 px-4 pb-3 max-md:px-0">
        {accessOn ? (
          <AccessFilterCard
            open={filtersOpen}
            onToggle={() => setFiltersOpen(!filtersOpen)}
            foldedCount={foldedFilterCount}
            activeCount={activeFilterCount}
            onClear={resetFacetFilters}
            t={accessT}
            // Who may do what stays in sight (权限, 状态, and to admins 授权对象); what the plugins are folds.
            main={<>{levelRow}{stateRow}{accessAdmin && subjectRow}</>}
            folded={<>{ownershipRow}{typeRow}{useCaseRow}{tagRow}</>}
          />
        ) : (
        <div className="rounded-xl border border-gray-200 bg-gradient-to-r from-slate-50 via-white to-white shadow-sm overflow-hidden">
          <div className="p-3 space-y-2">
            {typeRow}
          </div>

          {filtersOpen && (
            <div className="px-3 pb-2 space-y-2">
              {useCaseRow}
              {tagRow}
              {stateRow}
            </div>
          )}

          <div className="relative h-4 bg-gradient-to-r from-slate-50 via-white to-white">
            <button
              onClick={() => setFiltersOpen(!filtersOpen)}
              aria-label={filtersOpen ? text.collapseFilters : text.expandFilters}
              title={filtersOpen ? text.collapseFilters : text.expandFilters}
              className="absolute left-1/2 -top-px -translate-x-1/2 h-5 w-28 rounded-b-xl border border-t-0 border-slate-300 bg-slate-100 shadow-sm flex items-center justify-center gap-1 text-slate-500 hover:bg-white hover:text-slate-700 hover:border-slate-400"
            >
              <span className="text-[10px] leading-none">{text.moreFilters}</span>
              {foldedFilterCount > 0 && (
                <span data-testid="folded-filter-count" className="rounded-full bg-red-600 px-1 text-[10px] leading-3 text-white">{foldedFilterCount}</span>
              )}
              <ChevronRight className={`w-3 h-3 transition-transform ${filtersOpen ? '-rotate-90' : 'rotate-90'}`} />
            </button>
            {activeFilterCount > 0 && (
              <button
                onClick={resetFacetFilters}
                className="absolute right-3 top-1/2 -translate-y-1/2 text-xs text-gray-400 hover:text-gray-700"
              >
                {text.clear}
              </button>
            )}
          </div>
        </div>
        )}
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto overflow-x-hidden p-4 [scrollbar-gutter:stable] max-md:px-0">
        {visibleCatalogError && (
          <div className="mb-3 rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-800">
            {visibleCatalogError}
          </div>
        )}
        {viewMode === 'table' && accessAdmin && checked.size > 0 && (
          <BatchBar
            picked={Array.from(checked.values())}
            busy={actionId === 'batch'}
            text={text}
            eligible={batchEligible}
            onRun={action => void runBatch(action)}
            onAccess={setBatchAccessAction}
            onClear={() => setChecked(new Map())}
          />
        )}
        {viewMode === 'table' && accessOn ? (
          <AccessHubTable
            items={pagedItems}
            actionId={actionId}
            tagLabels={taxonomy?.tagLabels}
            useCaseLabels={taxonomy?.useCaseLabels}
            language={i18n.language}
            text={text}
            onSelect={entry => openEntry(entry)}
            onAction={runAction}
            access={{
              admin: accessAdmin,
              t: accessT,
              checked,
              onToggle: toggleChecked,
              onTogglePage: togglePage,
              sortKey,
              sortOrder,
              onSort: cycleSort,
              onOpenAccess: entry => openEntry(entry, 'access'),
              onUse: goUseEntry,
              onRequest: setRequestTarget,
            }}
          />
        ) : viewMode === 'table' ? (
          <HubTable
            items={pagedItems}
            actionId={actionId}
            tagLabels={taxonomy?.tagLabels}
            language={i18n.language}
            text={text}
            onSelect={entry => openEntry(entry)}
            onAction={runAction}
          />
        ) : treeLoading && treeItems.length === 0 ? (
          <div className="flex min-h-[360px] items-center justify-center rounded-lg border border-gray-200 bg-white">
            <LoadingSpinner delayMs={HUB_LOADING_DELAY_MS} />
          </div>
        ) : (
          <HubTree
            items={treeItems}
            actionId={actionId}
            text={text}
            onSelect={entry => openEntry(entry)}
            onAction={runAction}
            rowExtras={accessOn ? entry => (
              <>
                {entry.access && <OwnershipBadge t={accessT} summary={entry.access} />}
                <StateBadge state={entry.state} text={text} guidedKind={entry.guidedInstall?.kind} />
                {entry.access && (
                  <PluginRowActions
                    t={accessT}
                    access={entry.access}
                    admin={accessAdmin}
                    installed={entry.state !== 'available'}
                    hubActions={<ActionButtons item={entry} actionId={actionId} text={text} onAction={runAction} accessLook />}
                    onOpenAccess={() => openEntry(entry, 'access')}
                    onUse={() => goUseEntry(entry)}
                    onRequest={() => setRequestTarget(entry)}
                  />
                )}
              </>
            ) : undefined}
          />
        )}
        {viewMode === 'table' && accessOn && (
          <AccessPaginationBar
            total={totalItems}
            page={currentPage}
            pageSize={pageSize}
            totalPages={totalPages}
            text={text}
            t={accessT}
            onPageChange={setPage}
            onPageSizeChange={nextPageSize => {
              setPageSize(nextPageSize);
              setPage(1);
            }}
          />
        )}
      </div>

      {viewMode === 'table' && !accessOn && (
        <PaginationBar
          total={totalItems}
          page={currentPage}
          pageSize={pageSize}
          totalPages={totalPages}
          text={text}
          onPageChange={setPage}
          onPageSizeChange={nextPageSize => {
            setPageSize(nextPageSize);
            setPage(1);
          }}
        />
      )}

      {selected && !accessOn && (
        <PluginDetail
          entry={selected}
          language={i18n.language}
          onClose={() => setSelected(null)}
          onAction={runAction}
          actionId={actionId}
          text={text}
        />
      )}

      {drawer && accessOn && (
        <PluginDrawer
          key={`${drawer.entry.type}:${drawer.entry.id}`}
          target={{
            type: drawer.entry.type,
            id: drawer.entry.access?.runtimeId ?? drawer.entry.id,
            name: getHubName(drawer.entry, i18n.language),
            description: getHubDescription(drawer.entry, i18n.language),
            typeLabel: formatPluginTypeLabel(drawer.entry.type, i18n.language),
            entry: drawer.entry,
          }}
          initialTab={drawer.tab}
          stateBadge={<StateBadge state={drawer.entry.state} text={text} guidedKind={drawer.entry.guidedInstall?.kind} />}
          hubActions={<ActionButtons item={drawer.entry} actionId={actionId} text={text} onAction={runAction} accessLook />}
          onClose={() => setDrawer(null)}
          onChanged={reloadAfterAccessChange}
        />
      )}
      {requestTarget && (
        <RequestUseDialog
          type={requestTarget.type}
          id={requestTarget.access?.runtimeId ?? requestTarget.id}
          name={getHubName(requestTarget, i18n.language)}
          onClose={() => setRequestTarget(null)}
          onSent={reloadAfterAccessChange}
        />
      )}
      {batchAccessAction && (
        <BatchAccessDialog
          plugins={Array.from(checked.values()).map(entry => ({
            type: entry.type,
            id: entry.access?.runtimeId ?? entry.id,
            name: getHubName(entry, i18n.language),
            scope: entry.access?.scope,
          }))}
          action={batchAccessAction}
          onClose={() => setBatchAccessAction(null)}
          onDone={() => {
            setChecked(new Map());
            reloadAfterAccessChange();
          }}
        />
      )}
      {installAsk && (
        <InstallScopeDialog
          type={installAsk.entry.type}
          name={installAsk.entry.name}
          risk={installAsk.entry.risk}
          onCancel={() => {
            installAsk.resolve(null);
            setInstallAsk(null);
          }}
          onConfirm={choice => {
            installAsk.resolve(choice);
            setInstallAsk(null);
          }}
        />
      )}

      {suiteInstallProgress && (
        <SuiteInstallProgressPanel
          progress={suiteInstallProgress}
          language={i18n.language}
          onClose={() => setSuiteInstallProgress(null)}
        />
      )}
    </div>
  );
}

/**
 * The plugin rules' filter card (the v0.5 prototype's .hub-filter-card): 权限, 状态 and
 * (to admins) 授权对象 always shown, the rest folded under 更多筛选, 清空（N） on the right.
 */
function AccessFilterCard({ open, onToggle, foldedCount, activeCount, onClear, t, main, folded }: {
  open: boolean;
  onToggle: () => void;
  foldedCount: number;
  activeCount: number;
  onClear: () => void;
  t: TFunction;
  main: React.ReactNode;
  folded: React.ReactNode;
}) {
  return (
    <div className="overflow-hidden rounded-xl border border-gray-200 bg-gradient-to-r from-slate-50 via-white to-white shadow-sm">
      <div className="flex flex-col gap-2 px-3.5 pb-2 pt-3">{main}</div>
      {open && <div className="flex flex-col gap-2 border-t border-dashed border-gray-200 px-3.5 pb-2.5 pt-[9px]">{folded}</div>}
      <div className="relative flex h-[26px] items-center justify-center border-t border-gray-200 bg-gradient-to-r from-slate-50 via-white to-white">
        <button
          type="button"
          onClick={onToggle}
          aria-expanded={open}
          className="-mt-[5px] inline-flex h-[22px] items-center gap-1 rounded-b-[10px] border border-t-0 border-gray-300 bg-slate-100 px-3.5 text-[11px] font-medium text-slate-600 transition-colors hover:bg-white hover:text-slate-900"
        >
          <span data-testid="folded-filter-count">
            {open ? t('hub.lessFilters') : foldedCount > 0 ? t('hub.moreFiltersPicked', { count: foldedCount }) : t('hub.moreFilters')}
          </span>
          {open ? <ChevronUp className="h-3 w-3" /> : <ChevronDown className="h-3 w-3" />}
        </button>
        {activeCount > 0 && (
          <button
            type="button"
            onClick={onClear}
            className="absolute right-3.5 top-1/2 -translate-y-1/2 rounded px-1.5 py-0.5 text-xs text-slate-500 transition-colors hover:bg-slate-100 hover:text-slate-900"
          >
            {t('hub.clear', { count: activeCount })}
          </button>
        )}
      </div>
    </div>
  );
}

/** The plugin rules' pagination (the prototype's .pagination-bar), under the table. */
function AccessPaginationBar({ total, page, pageSize, totalPages, text, t, onPageChange, onPageSizeChange }: {
  total: number;
  page: number;
  pageSize: number;
  totalPages: number;
  text: HubText;
  t: TFunction;
  onPageChange: (page: number) => void;
  onPageSizeChange: (pageSize: number) => void;
}) {
  const start = total === 0 ? 0 : (page - 1) * pageSize + 1;
  const end = Math.min(total, page * pageSize);
  return (
    <div className="mt-3 flex flex-wrap items-center justify-between gap-3 rounded-[10px] border border-gray-200 bg-white px-3.5 py-[11px] text-[12.5px] text-slate-600">
      <div>{t('hub.showing', { start, end, total })}</div>
      <div className="flex items-center gap-2 whitespace-nowrap">
        <span>{text.perPage}</span>
        <select
          value={pageSize}
          onChange={e => onPageSizeChange(Number(e.target.value))}
          aria-label={text.perPage}
          className={`${INPUT} !px-2 !py-[3px] !text-[12.5px]`}
        >
          {[25, 50, 100].map(size => <option key={size} value={size}>{size}</option>)}
        </select>
        <button type="button" onClick={() => onPageChange(Math.max(1, page - 1))} disabled={page <= 1} className={BTN_XS}>
          {text.previous}
        </button>
        <span>{page} / {totalPages}</span>
        <button type="button" onClick={() => onPageChange(Math.min(totalPages, page + 1))} disabled={page >= totalPages} className={BTN_XS}>
          {text.next}
        </button>
      </div>
    </div>
  );
}

interface FilterOptionItem {
  value: string;
  label: string;
  count?: number;
  title?: string;
  /** The plugin rules' 授权对象 row: a shield for everyone and the roles, people for a group. */
  icon?: React.ReactNode;
}

function FilterRow({ label, value, options, onChange, soft = false }: {
  label: string;
  value: string;
  options: FilterOptionItem[];
  onChange: (value: string) => void;
  /** The plugin rules' look (v0.5 prototype): 全部 in grey when picked, any other value in red. */
  soft?: boolean;
}) {
  const renderOption = (option: FilterOptionItem) => {
    const active = value === option.value;
    if (soft) {
      const tone = !active
        ? 'border-transparent text-slate-600 hover:bg-slate-100 hover:text-slate-900'
        : option.value
          ? 'border-red-200 bg-red-50 font-medium text-red-600'
          : 'border-transparent bg-slate-200 font-medium text-slate-900';
      return (
        <button
          key={option.value || 'all'}
          title={option.title}
          onClick={() => onChange(option.value)}
          className={`inline-flex h-7 items-center gap-1 whitespace-nowrap rounded-[7px] border px-[9px] text-[12.5px] tabular-nums transition-colors ${tone}`}
        >
          {option.icon}
          {option.label}
          {option.count !== undefined && option.value && <span className="text-[11px] opacity-70">{option.count}</span>}
        </button>
      );
    }
    return (
      <button
        key={option.value || 'all'}
        title={option.title}
        onClick={() => onChange(option.value)}
        className={`inline-flex h-8 items-center whitespace-nowrap rounded-md px-2 py-1 font-medium tabular-nums transition-colors ${
          active
            ? 'bg-slate-800 text-white'
            : 'text-gray-600 hover:bg-white hover:text-gray-900'
        }`}
      >
        {option.label}
        {option.count !== undefined && option.value && (
          <span className={active ? 'ml-1 inline-block min-w-3 text-right text-slate-200' : 'ml-1 inline-block min-w-3 text-right text-gray-400'}>{option.count}</span>
        )}
      </button>
    );
  };
  const [allOption, ...facetOptions] = options;

  return (
    <div className="flex min-h-8 items-start gap-3 text-sm max-md:flex-col max-md:gap-1">
      <div className={`shrink-0 ${soft ? 'w-[76px] pt-1' : 'w-20 pt-1.5'} max-md:w-auto max-md:pt-0`}>
        <span className={soft
          ? 'inline-flex whitespace-nowrap rounded-full border border-gray-200 bg-slate-100 px-[9px] py-0.5 text-[11.5px] font-medium text-slate-600'
          : 'inline-flex px-2 py-0.5 rounded-full bg-slate-100 text-slate-600 border border-slate-200 text-xs font-medium'}>
          {label}
        </span>
      </div>
      <div className="flex-1 min-w-0 flex items-start gap-x-1 max-md:w-full">
        {allOption && <div className="shrink-0">{renderOption(allOption)}</div>}
        <div className="min-w-0 flex-1 flex flex-wrap gap-x-1 gap-y-1">
          {facetOptions.map(renderOption)}
        </div>
      </div>
    </div>
  );
}

function PaginationBar({ total, page, pageSize, totalPages, text, onPageChange, onPageSizeChange }: {
  total: number;
  page: number;
  pageSize: number;
  totalPages: number;
  text: HubText;
  onPageChange: (page: number) => void;
  onPageSizeChange: (pageSize: number) => void;
}) {
  const start = total === 0 ? 0 : (page - 1) * pageSize + 1;
  const end = Math.min(total, page * pageSize);
  return (
    <div className="h-12 shrink-0 px-4 py-2 border-t border-gray-200 bg-white flex items-center justify-between text-xs text-gray-500 max-md:h-auto max-md:flex-wrap max-md:gap-2">
      <div>
        {text.showing} {start}-{end} / {text.of} {total} {text.plugins}
      </div>
      <div className="flex items-center gap-2 max-md:whitespace-nowrap">
        <span>{text.perPage}</span>
        <select
          value={pageSize}
          onChange={e => onPageSizeChange(Number(e.target.value))}
          className="px-2 py-1 border border-gray-200 rounded-md bg-white outline-none"
        >
          {[25, 50, 100].map(size => <option key={size} value={size}>{size}</option>)}
        </select>
        <button
          onClick={() => onPageChange(Math.max(1, page - 1))}
          disabled={page <= 1}
          className="px-2 py-1 border border-gray-200 rounded-md hover:bg-gray-50 disabled:opacity-40"
        >
          {text.previous}
        </button>
        <span className="min-w-16 text-center">{page} / {totalPages}</span>
        <button
          onClick={() => onPageChange(Math.min(totalPages, page + 1))}
          disabled={page >= totalPages}
          className="px-2 py-1 border border-gray-200 rounded-md hover:bg-gray-50 disabled:opacity-40"
        >
          {text.next}
        </button>
      </div>
    </div>
  );
}

/** What the table adds while the plugin rules are on. */
interface HubTableAccess {
  admin: boolean;
  t: TFunction;
  checked: Map<string, HubCatalogEntry>;
  onToggle: (entry: HubCatalogEntry) => void;
  onTogglePage: (all: boolean) => void;
  sortKey: '' | 'state' | 'level';
  sortOrder: 'asc' | 'desc';
  onSort: (key: 'state' | 'level') => void;
  /** 授权 / 共享: the drawer on its 访问授权 tab. */
  onOpenAccess: (entry: HubCatalogEntry) => void;
  onUse: (entry: HubCatalogEntry) => void;
  onRequest: (entry: HubCatalogEntry) => void;
}

function SortHeader({ label, column, access }: {
  label: string;
  column: 'state' | 'level';
  access: HubTableAccess;
}) {
  const active = access.sortKey === column;
  const asc = active && access.sortOrder === 'asc';
  const desc = active && access.sortOrder === 'desc';
  const next = asc ? access.t('hub.sortDesc') : desc ? access.t('hub.sortNone') : access.t('hub.sortAsc');
  // The prototype's two small triangles: the order in force is the red one.
  return (
    <button
      type="button"
      onClick={() => access.onSort(column)}
      title={next}
      aria-sort={active ? (asc ? 'ascending' : 'descending') : 'none'}
      data-testid={`hub-sort-${column}`}
      className={`-mx-1 -my-0.5 inline-flex items-center gap-[5px] rounded-[5px] px-1 py-0.5 transition-colors hover:bg-slate-100 hover:text-slate-900 ${active ? 'text-red-600' : ''}`}
    >
      <span>{label}</span>
      <svg width="10" height="12" viewBox="0 0 10 12" fill="none" aria-hidden="true" className="shrink-0">
        <polygon points="5,1 9,5 1,5" className={asc ? 'fill-red-600' : 'fill-slate-400'} opacity={asc ? 1 : 0.42} />
        <polygon points="1,7.5 9,7.5 5,11.5" className={desc ? 'fill-red-600' : 'fill-slate-400'} opacity={desc ? 1 : 0.42} />
      </svg>
    </button>
  );
}

/** One row's access: who may use it (to managers) or what the user may do. */
function AccessCell({ item, access }: { item: HubCatalogEntry; access: HubTableAccess }) {
  const summary = item.access;
  if (!summary) return <span className="text-gray-300">-</span>;
  // The prototype: admins see who it is opened to, members their own level and where it comes from.
  return access.admin
    ? <ScopeSummary t={access.t} scope={summary.scope ?? []} />
    : <MyAccess t={access.t} summary={summary} />;
}

const XS_BUTTON = 'inline-flex items-center gap-1 whitespace-nowrap rounded-md border px-2 py-1 text-xs transition-colors disabled:cursor-not-allowed disabled:opacity-50';

/** The selection bar of the plugin rules' table (v0.5 prototype): what each batch step would touch. */
function BatchBar({ picked, busy, text, eligible, onRun, onAccess, onClear }: {
  picked: HubCatalogEntry[];
  busy: boolean;
  text: HubText;
  eligible: (entry: HubCatalogEntry, action: 'install' | 'update' | 'uninstall') => boolean;
  onRun: (action: 'install' | 'update' | 'uninstall') => void;
  onAccess: (action: 'open' | 'revoke') => void;
  onClear: () => void;
}) {
  const count = (action: 'install' | 'update' | 'uninstall') => picked.filter(entry => eligible(entry, action)).length;
  const install = count('install');
  const update = count('update');
  const uninstall = count('uninstall');
  return (
    <div data-testid="hub-batch-bar" className="mb-3 flex flex-wrap items-center justify-between gap-3 rounded-[10px] border border-blue-200 bg-blue-50 px-3.5 py-[9px] text-[13px] text-slate-900">
      <span className="inline-flex items-center">
        <span>
          {text.access.selectedBefore ? `${text.access.selectedBefore} ` : ''}
          <strong className="font-semibold">{picked.length}</strong> {text.access.selectedAfter}
        </span>
        {busy && <Loader2 className="ml-2 h-3.5 w-3.5 animate-spin text-slate-500" />}
      </span>
      <div className="flex flex-wrap items-center gap-1.5 max-md:w-full">
        <button type="button" disabled={busy || !install} title={install ? undefined : text.access.batchNoneInstall} onClick={() => onRun('install')} className={BTN_XS}>
          <Download className="h-3 w-3" />{text.access.batchCount(text.access.batchInstall, install)}
        </button>
        <button type="button" disabled={busy || !update} title={update ? undefined : text.access.batchNoneUpdate} onClick={() => onRun('update')} className={BTN_XS}>
          <RefreshCw className="h-3 w-3" />{text.access.batchCount(text.access.batchUpdate, update)}
        </button>
        <button type="button" disabled={busy || !uninstall} title={uninstall ? undefined : text.access.batchNoneUninstall} onClick={() => onRun('uninstall')} className={BTN_XS_DANGER}>
          <Trash2 className="h-3 w-3" />{text.access.batchCount(text.access.batchUninstall, uninstall)}
        </button>
        {/* On a phone the bar wraps and the divider would start the second line. */}
        <span aria-hidden="true" className="mx-0.5 h-4 w-px bg-blue-200 max-md:hidden" />
        <button type="button" disabled={busy} onClick={() => onAccess('open')} className={BTN_XS_PRIMARY}>
          {text.access.batchAccess}
        </button>
        <button type="button" disabled={busy} onClick={() => onAccess('revoke')} className={BTN_XS}>
          {text.access.batchRevoke}
        </button>
        <button type="button" disabled={busy} onClick={onClear} className={BTN_XS_GHOST}>
          {text.access.clearSelection}
        </button>
      </div>
    </div>
  );
}

function HubTable({ items, actionId, tagLabels, language, text, onSelect, onAction }: {
  items: HubCatalogEntry[];
  actionId: string | null;
  tagLabels?: Record<string, HubTaxonomyLabel>;
  language: string;
  text: HubText;
  onSelect: (entry: HubCatalogEntry) => void;
  onAction: (entry: HubCatalogEntry, action: 'install' | 'update' | 'uninstall') => void;
}) {
  return (
    <div className="min-h-full bg-white border border-gray-200 rounded-xl overflow-hidden max-md:overflow-x-auto">
      <table className="min-w-full table-fixed text-xs max-md:min-w-[40rem]">
        <colgroup>
          <col style={{ width: '7%' }} />
          <col style={{ width: '38%' }} />
          <col style={{ width: '31%' }} />
          <col style={{ width: '10%' }} />
          <col style={{ width: '14%' }} />
        </colgroup>
        <thead className="bg-gray-50 text-gray-500">
          <tr>
            <th className="text-left px-3 py-2 font-medium">{text.type}</th>
            <th className="text-left px-3 py-2 font-medium">{text.name}</th>
            <th className="text-left px-3 py-2 font-medium">Tag</th>
            <th className="text-left px-3 py-2 font-medium">{text.status}</th>
            <th className="text-right px-3 py-2 font-medium">{text.action}</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-gray-100">
          {items.map(item => (
            <tr key={`${item.type}:${item.id}`} className="hover:bg-gray-50">
              <td className="px-3 py-2 text-gray-500">{formatPluginTypeLabel(item.type, language)}</td>
              <td className="max-w-0 px-3 py-2">
                <button onClick={() => onSelect(item)} className="w-full text-left">
                  <div className="truncate font-medium text-gray-900 hover:text-slate-700">{getHubName(item, language)}</div>
                  <div className="truncate text-[11px] text-gray-500">{getHubDescription(item, language)}</div>
                </button>
              </td>
              <td className="max-w-0 px-3 py-2">
                <div className="flex gap-1 overflow-hidden">
                  {item.tags.slice(0, 3).map(tag => (
                    <Badge key={tag} title={tag}>{formatTaxonomyLabel(tag, tagLabels, language)}</Badge>
                  ))}
                </div>
              </td>
              <td className="px-3 py-2"><StateBadge state={item.state} text={text} guidedKind={item.guidedInstall?.kind} /></td>
              <td className="px-3 py-2 text-right"><ActionButtons item={item} actionId={actionId} text={text} onAction={onAction} /></td>
            </tr>
          ))}
          {items.length === 0 && (
            <tr><td colSpan={5} className="px-4 py-12 text-center text-gray-400">{text.noMatches}</td></tr>
          )}
        </tbody>
      </table>
    </div>
  );
}

/**
 * The table while the plugin rules are on, laid out like the v0.5 prototype:
 * the plugin with its type, owner, use case and tags; the version; the state;
 * who may use it (admins) or the user's own access; the buttons.
 */
function AccessHubTable({ items, actionId, tagLabels, useCaseLabels, language, text, onSelect, onAction, access }: {
  items: HubCatalogEntry[];
  actionId: string | null;
  tagLabels?: Record<string, HubTaxonomyLabel>;
  useCaseLabels?: Record<string, HubTaxonomyLabel>;
  language: string;
  text: HubText;
  onSelect: (entry: HubCatalogEntry) => void;
  onAction: (entry: HubCatalogEntry, action: 'install' | 'update' | 'uninstall') => void;
  access: HubTableAccess;
}) {
  const selectable = access.admin;
  const pageChecked = selectable && items.length > 0 && items.every(item => access.checked.has(`${item.type}:${item.id}`));
  const someChecked = selectable && items.some(item => access.checked.has(`${item.type}:${item.id}`));
  // As the prototype's table: every column fits the page; below 768px each row is a card (no heads, no checkbox).
  const cell = 'border-b border-gray-200 px-3.5 py-3 align-middle max-md:block max-md:border-0 max-md:px-0 max-md:py-1';
  const head = 'whitespace-nowrap border-b border-gray-200 bg-slate-50 px-3.5 py-2.5 text-left text-xs font-medium text-slate-500';
  return (
    <div className="overflow-hidden rounded-xl border border-gray-200 bg-white shadow-sm">
      <table className="w-full table-fixed border-collapse text-[13.5px] max-md:block [&_tbody_tr:last-child_td]:border-b-0">
        <colgroup>
          {selectable && <col style={{ width: '36px' }} />}
          <col />
          <col style={{ width: '82px' }} />
          <col style={{ width: '104px' }} />
          <col style={{ width: '27%' }} />
          <col style={{ width: '176px' }} />
        </colgroup>
        <thead className="max-md:hidden">
          <tr>
            {selectable && (
              <th className={head}>
                <input
                  type="checkbox"
                  aria-label={text.access.selectPage}
                  title={text.access.selectPage}
                  data-testid="hub-select-page"
                  className="h-3.5 w-3.5 accent-red-600 align-middle"
                  checked={pageChecked}
                  ref={element => { if (element) element.indeterminate = someChecked && !pageChecked; }}
                  onChange={event => access.onTogglePage(event.target.checked)}
                />
              </th>
            )}
            <th className={head}>{text.access.plugin}</th>
            <th className={head}>{text.access.version}</th>
            <th className={head}><SortHeader label={text.status} column="state" access={access} /></th>
            <th className={head}>
              <SortHeader label={access.admin ? access.t('hub.scopeColumn') : access.t('hub.myAccess')} column="level" access={access} />
            </th>
            <th className={`${head} text-right`}>{text.action}</th>
          </tr>
        </thead>
        <tbody className="max-md:block">
          {items.map(item => {
            const key = `${item.type}:${item.id}`;
            // A personal plugin found on disk has no version of its own (the model's 0.0.0 placeholder).
            const version = item.installedVersion || (item.source === 'local' ? '' : item.version);
            return (
              <tr key={key} className="transition-colors hover:bg-slate-50 max-md:block max-md:border-b max-md:border-gray-200 max-md:px-3.5 max-md:py-3 max-md:last:border-b-0">
                {selectable && (
                  <td className={`${cell} max-md:hidden`}>
                    <input
                      type="checkbox"
                      aria-label={`${text.access.select} ${getHubName(item, language)}`}
                      className="h-3.5 w-3.5 accent-red-600 align-middle"
                      checked={access.checked.has(key)}
                      onChange={() => access.onToggle(item)}
                    />
                  </td>
                )}
                <td className={`max-w-0 ${cell} max-md:max-w-none`}>
                  <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                    <button
                      type="button"
                      onClick={() => onSelect(item)}
                      className="min-w-0 text-left text-sm font-medium text-slate-900 [overflow-wrap:anywhere] hover:text-red-600 hover:underline"
                    >
                      {getHubName(item, language)}
                    </button>
                    <span className={`${SQUARE} ${NEUTRAL_SQUARE}`}>{formatPluginTypeLabel(item.type, language)}</span>
                    {item.access && <OwnershipBadge t={access.t} summary={item.access} />}
                  </div>
                  <div className="mt-0.5 line-clamp-2 text-[12.5px] leading-[1.45] text-slate-500">{getHubDescription(item, language)}</div>
                  {(item.useCases?.length > 0 || item.tags.length > 0) && (
                    <div className="mt-[5px] flex flex-wrap gap-1">
                      {item.useCases?.slice(0, 1).map(useCase => (
                        <span key={useCase} title={useCase} className={`${SQUARE} ${NEUTRAL_SQUARE} max-w-[10rem]`}>
                          <span className="truncate">{formatTaxonomyLabel(useCase, useCaseLabels, language)}</span>
                        </span>
                      ))}
                      {item.tags.slice(0, 3).map(tag => (
                        <span key={tag} title={tag} className={`${SQUARE} ${NEUTRAL_SQUARE} max-w-[10rem]`}>
                          <span className="truncate">#{formatTaxonomyLabel(tag, tagLabels, language)}</span>
                        </span>
                      ))}
                    </div>
                  )}
                </td>
                <td className={`${cell} font-mono text-[12.5px] text-slate-600`}>{version ? `v${version}` : '-'}</td>
                <td className={cell}><StateBadge state={item.state} text={text} guidedKind={item.guidedInstall?.kind} /></td>
                <td className={`max-w-0 ${cell} max-md:max-w-none`}><AccessCell item={item} access={access} /></td>
                <td className={`${cell} text-right`}>
                  {item.access ? (
                    <PluginRowActions
                      t={access.t}
                      access={item.access}
                      admin={access.admin}
                      installed={item.state !== 'available'}
                      hubActions={<ActionButtons item={item} actionId={actionId} text={text} onAction={onAction} accessLook />}
                      onOpenAccess={() => access.onOpenAccess(item)}
                      onUse={() => access.onUse(item)}
                      onRequest={() => access.onRequest(item)}
                    />
                  ) : (
                    <ActionButtons item={item} actionId={actionId} text={text} onAction={onAction} accessLook />
                  )}
                </td>
              </tr>
            );
          })}
          {items.length === 0 && (
            <tr><td colSpan={selectable ? 6 : 5} className="px-4 py-9 text-center text-slate-500">{access.t('hub.empty')}</td></tr>
          )}
        </tbody>
      </table>
    </div>
  );
}

function HubTree({ items, actionId, text, onSelect, onAction, rowExtras }: {
  items: HubCatalogEntry[];
  actionId: string | null;
  text: HubText;
  onSelect: (entry: HubCatalogEntry) => void;
  onAction: (entry: HubCatalogEntry, action: 'install' | 'update' | 'uninstall') => void;
  /** With the plugin rules on: the owner, the state and the row's buttons, in place of the compact install button. */
  rowExtras?: (entry: HubCatalogEntry) => React.ReactNode;
}) {
  const root = useMemo(() => {
    const rootNode: HubTreeNode = { name: 'flockshub', path: 'flockshub', children: [] };
    const nodeMap = new Map<string, HubTreeNode>([[rootNode.path, rootNode]]);

    const ensureNode = (parent: HubTreeNode, name: string) => {
      const path = `${parent.path}/${name}`;
      let node = nodeMap.get(path);
      if (!node) {
        node = { name, path, children: [] };
        nodeMap.set(path, node);
        parent.children.push(node);
      }
      return node;
    };

    items.forEach(item => {
      // A personal plugin has no manifest in the hub: it sits under plugins/<type>/ as in the prototype.
      const parts = item.source === 'local'
        ? ['plugins', `${item.type}s`, item.id]
        : item.manifestPath.split('/').filter(Boolean);
      const packageParts = parts[parts.length - 1] === 'manifest.json' ? parts.slice(0, -1) : parts;
      let current = rootNode;
      packageParts.forEach(part => {
        current = ensureNode(current, part);
      });
      current.entry = item;
    });

    const sortNode = (node: HubTreeNode) => {
      node.children.sort((a, b) => {
        if (a.entry && !b.entry) return 1;
        if (!a.entry && b.entry) return -1;
        return a.name.localeCompare(b.name);
      });
      node.children.forEach(sortNode);
    };
    sortNode(rootNode);
    return rootNode;
  }, [items]);

  return (
    <div className="min-h-full bg-white border border-gray-200 rounded-xl p-3">
      <HubTreeNodeView node={root} depth={0} actionId={actionId} text={text} onSelect={onSelect} onAction={onAction} rowExtras={rowExtras} root />
    </div>
  );
}

interface HubTreeNode {
  name: string;
  path: string;
  children: HubTreeNode[];
  entry?: HubCatalogEntry;
}

function HubTreeNodeView({ node, depth, actionId, text, onSelect, onAction, rowExtras, root = false }: {
  node: HubTreeNode;
  depth: number;
  actionId: string | null;
  text: HubText;
  onSelect: (entry: HubCatalogEntry) => void;
  onAction: (entry: HubCatalogEntry, action: 'install' | 'update' | 'uninstall') => void;
  rowExtras?: (entry: HubCatalogEntry) => React.ReactNode;
  root?: boolean;
}) {
  const [open, setOpen] = useState(depth < 2);
  const hasChildren = node.children.length > 0;
  const paddingLeft = `${depth * 18 + 8}px`;

  return (
    <div>
      <div
        className="flex items-center gap-2 py-1.5 pr-2 rounded-lg hover:bg-gray-50"
        style={{ paddingLeft }}
      >
        {hasChildren ? (
          <button onClick={() => setOpen(!open)} className="shrink-0">
            <ChevronRight className={`w-4 h-4 text-gray-400 transition-transform ${open ? 'rotate-90' : ''}`} />
          </button>
        ) : (
          <span className="w-4 shrink-0" />
        )}
        {hasChildren ? (
          open ? <FolderOpen className="w-4 h-4 shrink-0 text-amber-500" /> : <Folder className="w-4 h-4 shrink-0 text-amber-500" />
        ) : (
          <FileText className="w-4 h-4 shrink-0 text-gray-400" />
        )}
        {node.entry ? (
          <button onClick={() => onSelect(node.entry!)} className="flex-1 min-w-0 text-left">
            <span className="truncate font-mono text-sm text-gray-800">{node.name}</span>
          </button>
        ) : (
          <button onClick={() => hasChildren && setOpen(!open)} className="flex-1 min-w-0 text-left">
            <span className={root ? 'font-medium text-gray-800' : 'font-mono text-sm text-gray-800'}>{node.name}</span>
            <span className="ml-2 text-xs text-gray-400">({countPluginNodes(node)})</span>
          </button>
        )}
        {node.entry && rowExtras && rowExtras(node.entry)}
        {node.entry && !rowExtras && <StateBadge state={node.entry.state} text={text} guidedKind={node.entry.guidedInstall?.kind} />}
        {node.entry && !rowExtras && <ActionButtons item={node.entry} actionId={actionId} text={text} onAction={onAction} compact />}
      </div>
      {open && (
        <div>
          {node.children.map(child => (
            <HubTreeNodeView
              key={child.path}
              node={child}
              depth={depth + 1}
              actionId={actionId}
              text={text}
              onSelect={onSelect}
              onAction={onAction}
              rowExtras={rowExtras}
            />
          ))}
        </div>
      )}
    </div>
  );
}

function countPluginNodes(node: HubTreeNode): number {
  return (node.entry ? 1 : 0) + node.children.reduce((sum, child) => sum + countPluginNodes(child), 0);
}

function PluginDetail({ entry, language, onClose, onAction, actionId, text }: {
  entry: HubCatalogEntry;
  language: string;
  onClose: () => void;
  actionId: string | null;
  text: HubText;
  onAction: (entry: HubCatalogEntry, action: 'install' | 'update' | 'uninstall') => void;
}) {
  const [manifest, setManifest] = useState<HubManifest | null>(null);
  const [tree, setTree] = useState<HubFileNode | null>(null);
  const [content, setContent] = useState<HubFileContent | null>(null);
  const [workflowJson, setWorkflowJson] = useState<WorkflowJSON | null>(null);
  const [workflowError, setWorkflowError] = useState<string | null>(null);
  const [activeTab, setActiveTab] = useState<'overview' | 'flow' | 'files' | 'deps' | 'permissions' | 'versions'>(
    entry.type === 'workflow' ? 'flow' : entry.type === 'skill' ? 'files' : 'overview'
  );

  useEffect(() => {
    setManifest(null);
    setTree(null);
    setContent(null);
    setWorkflowJson(null);
    setWorkflowError(null);
    setActiveTab(entry.type === 'workflow' ? 'flow' : entry.type === 'skill' ? 'files' : 'overview');
    hubAPI.get(entry.type, entry.id).then(res => setManifest(res.data));
    hubAPI.files(entry.type, entry.id).then(res => setTree(res.data));
    if (entry.type === 'skill') {
      hubAPI.fileContent(entry.type, entry.id, 'SKILL.md')
        .then(res => setContent(res.data))
        .catch(() => undefined);
    }
    if (entry.type === 'workflow') {
      hubAPI.fileContent(entry.type, entry.id, 'workflow.json')
        .then(res => {
          try {
            setWorkflowJson(JSON.parse(res.data.content) as WorkflowJSON);
          } catch (err) {
            // JSON.parse always throws an Error, so the localized label must be the lead text;
          // the engine message is kept as a hint for whoever edits the plugin.
          setWorkflowError(err instanceof Error ? `${text.parseWorkflowFailed}: ${err.message}` : text.parseWorkflowFailed);
          }
        })
        .catch(err => {
          setWorkflowError(`${text.readWorkflowFailed}: ${extractErrorMessage(err, text.unknownError)}`);
        });
    }
  }, [entry.type, entry.id, text.parseWorkflowFailed, text.readWorkflowFailed, text.unknownError]);

  const openFile = async (path: string) => {
    const res = await hubAPI.fileContent(entry.type, entry.id, path);
    setContent(res.data);
  };

  return (
    // Below the fixed workspace header (h-14, z-50): starting at the top of
    // the viewport put the title and the close button under it.
    <div className="fixed top-14 bottom-0 right-0 z-40 w-[860px] max-w-[95vw] bg-white border-l border-gray-200 shadow-xl flex flex-col max-md:max-w-full">
      <div className="px-5 py-4 border-b border-gray-200 flex items-start justify-between max-md:gap-3 max-md:px-4">
        <div className="max-md:min-w-0">
          <div className="flex items-center gap-2 max-md:flex-wrap">
            <h2 className="text-lg font-semibold text-gray-900">{getHubName(entry, language)}</h2>
            <StateBadge state={entry.state} text={text} guidedKind={entry.guidedInstall?.kind} />
          </div>
          <p className="text-sm text-gray-500 mt-1">{getHubDescription(entry, language)}</p>
        </div>
        <button onClick={onClose} className="p-1 rounded-lg hover:bg-gray-100 max-md:shrink-0"><X className="w-5 h-5" /></button>
      </div>
      <div className="px-5 py-3 border-b border-gray-100 flex items-center justify-between max-md:flex-wrap max-md:gap-2 max-md:px-4">
        <div className="flex gap-2 max-md:w-full max-md:overflow-x-auto">
          {((entry.type === 'workflow'
            ? ['overview', 'flow', 'files', 'deps', 'permissions', 'versions']
            : ['overview', 'files', 'deps', 'permissions', 'versions']) as Array<'overview' | 'flow' | 'files' | 'deps' | 'permissions' | 'versions'>).map(tab => (
            <button
              key={tab}
              onClick={() => setActiveTab(tab)}
              className={`px-3 py-1.5 text-sm rounded-lg max-md:shrink-0 max-md:whitespace-nowrap ${activeTab === tab ? 'bg-slate-800 text-white' : 'text-gray-600 hover:bg-gray-100'}`}
            >
              {text.tabs[tab]}
            </button>
          ))}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <ActionButtons item={entry} actionId={actionId} text={text} onAction={onAction} />
        </div>
      </div>
      <div className="flex-1 overflow-hidden">
        {activeTab === 'overview' && (
          <div className="p-5 space-y-4 overflow-auto h-full text-sm max-md:p-4">
            <InfoBlock label="ID" value={entry.id} />
            <InfoBlock label={text.type} value={formatPluginTypeLabel(entry.type, language)} />
            <InfoBlock label="Tag" value={entry.tags.join(', ') || '-'} />
            <InfoBlock label={text.useCase} value={entry.useCases.join(', ') || '-'} />
            <InfoBlock label={text.trust} value={entry.trust} />
            <InfoBlock label={text.manifest} value={entry.manifestPath} />
            {entry.type === 'component' && manifest?.components?.length ? (
              <div>
                <div className="text-xs text-gray-400 mb-2">
                  {language.toLowerCase().startsWith('zh') ? '套件内容' : 'Suite items'}
                </div>
                <div className="space-y-2">
                  {manifest.components.map((item) => (
                    <div
                      key={`${item.type}:${item.id}`}
                      className="flex items-center justify-between rounded-lg border border-gray-200 bg-gray-50 px-3 py-2"
                    >
                      <span className="font-mono text-gray-800">{item.id}</span>
                      <span className="text-xs text-gray-500">{formatPluginTypeLabel(item.type, language)}</span>
                    </div>
                  ))}
                </div>
              </div>
            ) : null}
          </div>
        )}
        {activeTab === 'flow' && (
          <div className="h-full bg-slate-50">
            {workflowJson ? (
              <div className="h-full">
                <div className="h-10 px-4 border-b border-gray-200 bg-white flex items-center gap-2 text-sm text-gray-600">
                  <GitBranch className="w-4 h-4" />
                  <span>{text.workflowDiagram}</span>
                </div>
                <div className="h-[calc(100%-2.5rem)]">
                  <Suspense fallback={<div className="h-full flex items-center justify-center"><LoadingSpinner /></div>}>
                    <FlowCanvas workflowJson={workflowJson} editable={false} />
                  </Suspense>
                </div>
              </div>
            ) : workflowError ? (
              <div className="h-full flex items-center justify-center text-sm text-red-500">{workflowError}</div>
            ) : (
              <div className="h-full flex items-center justify-center"><LoadingSpinner /></div>
            )}
          </div>
        )}
        {activeTab === 'files' && (
          <div className="h-full grid grid-cols-[280px_1fr] max-md:grid-cols-1 max-md:grid-rows-[auto_minmax(0,1fr)]">
            <div className="border-r border-gray-200 overflow-auto p-3 max-md:max-h-48 max-md:border-b max-md:border-r-0">
              {tree ? <FileTree node={tree} onOpen={openFile} root /> : <LoadingSpinner />}
            </div>
            <div className="overflow-auto">
              {content ? (
                <div className="h-full flex flex-col">
                  <div className="px-4 py-2 border-b border-gray-100 text-xs text-gray-500 font-mono">{content.path} · {content.size} bytes</div>
                  <pre className="p-4 text-xs leading-relaxed whitespace-pre-wrap font-mono text-gray-800">{content.content}</pre>
                </div>
              ) : (
                <div className="h-full flex items-center justify-center text-gray-400 text-sm">{text.selectFile}</div>
              )}
            </div>
          </div>
        )}
        {activeTab === 'deps' && <JsonPanel data={manifest?.dependencies ?? {}} />}
        {activeTab === 'permissions' && <JsonPanel data={{ permissions: manifest?.permissions, risk: manifest?.risk }} />}
        {activeTab === 'versions' && <JsonPanel data={{ bundledVersion: entry.version, installedVersion: entry.installedVersion, source: entry.source, installPath: entry.installPath }} />}
      </div>
    </div>
  );
}

function FileTree({ node, onOpen, root = false }: { node: HubFileNode; onOpen: (path: string) => void; root?: boolean }) {
  const [open, setOpen] = useState(root);
  if (node.type === 'file') {
    return (
      <button
        onClick={() => node.previewable && onOpen(node.path)}
        disabled={!node.previewable}
        className="w-full flex items-center gap-2 px-2 py-1.5 rounded text-left text-sm hover:bg-gray-50 disabled:opacity-40"
      >
        <FileText className="w-4 h-4 text-gray-400" />
        <span className="truncate font-mono">{node.name}</span>
      </button>
    );
  }
  return (
    <div>
      {!root && (
        <button onClick={() => setOpen(!open)} className="w-full flex items-center gap-2 px-2 py-1.5 rounded text-left text-sm hover:bg-gray-50">
          <ChevronRight className={`w-4 h-4 text-gray-400 ${open ? 'rotate-90' : ''}`} />
          <Folder className="w-4 h-4 text-amber-500" />
          <span className="truncate font-mono">{node.name}</span>
        </button>
      )}
      {(open || root) && (
        <div className={root ? '' : 'ml-4'}>
          {node.children.map(child => <FileTree key={child.path || child.name} node={child} onOpen={onOpen} />)}
        </div>
      )}
    </div>
  );
}

function ActionButtons({ item, actionId, text, onAction, compact = false, accessLook = false }: {
  item: HubCatalogEntry;
  actionId: string | null;
  text: HubText;
  compact?: boolean;
  onAction: (entry: HubCatalogEntry, action: 'install' | 'update' | 'uninstall') => void;
  /** The plugin rules' screens: the prototype's .btn-xs, 卸载 in red. */
  accessLook?: boolean;
}) {
  const { user } = useAuth();
  const busy = actionId?.startsWith(`${item.type}:${item.id}:`);
  const buttonClass = accessLook
    ? BTN_XS
    : compact
      ? 'p-1.5 rounded-md border border-gray-200 hover:bg-gray-50 disabled:opacity-50'
      : 'inline-flex items-center gap-1 whitespace-nowrap px-2 py-1 rounded-md border border-gray-200 text-xs hover:bg-gray-50 disabled:opacity-50';
  if (busy) return <Loader2 className="w-4 h-4 animate-spin text-gray-400" />;
  // A plugin made locally is not the hub's to install or remove: its own page manages it.
  if (item.source === 'local') return null;
  // The REA plugin follows its own unified state; members may also use it once it is ready.
  if (item.guidedInstall?.kind === 'rea') return <ReaHubActions compact={compact} />;
  if (user?.role !== 'admin') return null;
  // A colleague's plugin waiting for its share to be decided is only looked at (the server refuses too).
  if (item.access && !item.access.canManage) return null;
  if (item.native && item.state === 'installed') return null;
  if (item.guidedInstall) {
    // Rex installs and verifies it in a conversation; there is no file copy to update or remove.
    if (item.state !== 'available' && item.state !== 'partial') return null;
    return (
      <button className={buttonClass} title={text.guidedInstallHint} onClick={() => onAction(item, 'install')}>
        <Download className="w-3.5 h-3.5" />{!compact && text.actions.install}
      </button>
    );
  }
  if (item.state === 'available') return <button className={buttonClass} onClick={() => onAction(item, 'install')}><Download className="w-3.5 h-3.5" />{!compact && text.actions.install}</button>;
  if (item.state === 'partial') return <button className={buttonClass} title={text.actions.repair} aria-label={text.actions.repair} onClick={() => onAction(item, 'install')}><Download className="w-3.5 h-3.5" />{!compact && text.actions.repair}</button>;
  if (item.state === 'updateAvailable') return <button className={buttonClass} onClick={() => onAction(item, 'update')}><RefreshCw className="w-3.5 h-3.5" />{!compact && text.actions.update}</button>;
  if (item.state === 'installed') {
    const uninstallClass = accessLook ? BTN_XS_DANGER : buttonClass;
    return (
      <button className={uninstallClass} onClick={() => onAction(item, 'uninstall')}><Trash2 className="w-3.5 h-3.5" />{!compact && text.actions.uninstall}</button>
    );
  }
  return null;
}

function StateBadge({ state, text, guidedKind }: { state: string; text: HubText; guidedKind?: string }) {
  const cls = state === 'installed'
    ? 'bg-green-50 text-green-700 border-green-200'
    : state === 'available'
      ? 'bg-blue-50 text-blue-700 border-blue-200'
      : 'bg-amber-50 text-amber-700 border-amber-200';
  const badge = <span className={`inline-flex items-center gap-1 whitespace-nowrap px-2 py-0.5 rounded-full border text-xs ${cls}`}>{state === 'installed' && <CheckCircle className="w-3 h-3" />}{text.states[state as keyof HubText['states']] || state}</span>;
  // REA shows the unified plugin state (未安装 … 卸载失败) once it is read.
  return guidedKind === 'rea' ? <ReaStateBadge fallback={badge} /> : badge;
}

function Badge({ children, title }: { children: React.ReactNode; title?: string }) {
  return <span title={title} className="max-w-full shrink-0 truncate whitespace-nowrap px-1.5 py-0.5 bg-gray-100 text-gray-500 rounded text-[10px]">{children}</span>;
}

function InfoBlock({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <div className="text-xs text-gray-400 mb-1">{label}</div>
      <div className="text-gray-800">{value}</div>
    </div>
  );
}

function JsonPanel({ data }: { data: any }) {
  return <pre className="h-full overflow-auto p-5 text-xs font-mono whitespace-pre-wrap">{JSON.stringify(data, null, 2)}</pre>;
}
