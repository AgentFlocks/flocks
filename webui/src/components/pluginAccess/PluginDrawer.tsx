import { Suspense, lazy, useCallback, useEffect, useMemo, useState, type ReactNode } from 'react';
import { useNavigate } from 'react-router-dom';
import { Trans, useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import { CheckCircle, ExternalLink, FileText, GitBranch, Plus, Trash2, UserCog, X } from 'lucide-react';
import {
  hubAPI,
  type HubCatalogEntry,
  type HubFileContent,
  type HubFileNode,
  type HubManifest,
  type HubPluginType,
} from '@/api/hub';
import { workflowAPI, type WorkflowJSON } from '@/api/workflow';
import {
  pluginAccessAPI,
  type AccessLevel,
  type Grant,
  type GrantLevel,
  type GrantSubject,
  type PluginAccessView,
} from '@/api/pluginAccess';
import { notifyPluginAccessChanged, usePluginAccessStatus } from '@/hooks/usePluginAccessStatus';
import { useToast } from '@/components/common/Toast';
import LoadingSpinner from '@/components/common/LoadingSpinner';
import { extractErrorMessage } from '@/utils/error';
import { NEUTRAL_PILL, PILL, SQUARE, NEUTRAL_SQUARE, TONE, levelLabel, subjectName } from './AccessBadges';
import AddGrantModal, { subjectKey, type AddGrantResult, type PluginDependency } from './AddGrantModal';
import TransferModal from './TransferModal';
import RequestUseDialog from './RequestUseDialog';
import PluginRowActions from './RowActions';
import { startPluginUse } from './startUse';
import { flowNodeDeps, flowNodeNotes } from './flowDeps';
import { BTN, BTN_SM, BTN_SM_PRIMARY, BTN_XS_DANGER, ICON_BTN, INFO_BANNER, INPUT_SM, JSON_BOX } from './styles';

const FlowCanvas = lazy(() => import('@/pages/WorkflowDetail/FlowCanvas'));

export type DrawerTab = 'overview' | 'flow' | 'files' | 'deps' | 'access' | 'versions';

/** The plugin a drawer shows: its own id (the rules', Rex's) and, when the hub lists it, its hub row. */
export interface PluginDrawerTarget {
  type: HubPluginType;
  id: string;
  name: string;
  description?: string;
  /** Skill, Workflow, 设备 …: the hub's type column. */
  typeLabel?: string;
  /** The hub's row; left out, the drawer looks it up (a capability page opening it). */
  entry?: HubCatalogEntry | null;
}

interface GrantRow {
  subject: GrantSubject;
  level: GrantLevel;
  label: string;
  inactive: boolean;
  members: number;
  /** No rule yet: the everyone-may-use default, shown as the 全员 row it amounts to. */
  virtual?: boolean;
}

const RANK: Record<string, number> = { none: 0, view: 1, use: 2, edit: 3 };
const RISK_TONE: Record<string, string> = { high: TONE.red, medium: TONE.amber, low: TONE.green };

function flatten(node: HubFileNode): HubFileNode[] {
  return node.type === 'file' ? [node] : node.children.flatMap(flatten);
}

function localPage(type: string, id: string): string | null {
  if (type === 'workflow') return `/workflows/${encodeURIComponent(id)}`;
  if (type === 'agent') return '/agents';
  if (type === 'skill') return '/skills';
  return null;
}

function StateBadge({ t, state }: { t: TFunction; state?: string }) {
  if (!state) return null;
  const tone = state === 'installed' ? TONE.green : state === 'available' ? TONE.blue : TONE.amber;
  return (
    <span className={`${PILL} ${tone}`}>
      {state === 'installed' && <CheckCircle className="h-3 w-3" />}
      {t(`drawer.states.${state}`, { defaultValue: state })}
    </span>
  );
}

/**
 * The v0.5 prototype's plugin drawer: 780px from the right over the whole page,
 * 概览 / 流程图 / 文件 / 依赖 / 访问授权 (共享与所有权 on a personal plugin) /
 * 版本 as underline tabs, the plugin's buttons on the right of the tabs.  The
 * hub's rows, the capability pages' 共享 / 谁能用 buttons and the approval
 * lists all open this one.
 */
export default function PluginDrawer({
  target,
  initialTab,
  stateBadge,
  hubActions,
  onClose,
  onChanged,
}: {
  target: PluginDrawerTarget;
  initialTab?: DrawerTab;
  /** The hub's own state badge (REA's included); left out, one from the row's state. */
  stateBadge?: ReactNode;
  /** The hub's 安装 / 补全安装 / 更新 / 卸载 for an admin on an official plugin. */
  hubActions?: ReactNode;
  onClose: () => void;
  /** Something about who may use it changed: the list behind reloads. */
  onChanged?: () => void;
}) {
  const { t, ready } = useTranslation('pluginAccess', { useSuspense: false });
  const navigate = useNavigate();
  const toast = useToast();
  const status = usePluginAccessStatus();
  const admin = Boolean(status?.isAdmin);
  const [entry, setEntry] = useState<HubCatalogEntry | null>(target.entry ?? null);
  const [view, setView] = useState<PluginAccessView | null>(null);
  const [viewError, setViewError] = useState<string | null>(null);
  const [manifest, setManifest] = useState<HubManifest | null>(null);
  const [files, setFiles] = useState<HubFileNode[] | null>(null);
  const [content, setContent] = useState<HubFileContent | null>(null);
  const [filesError, setFilesError] = useState<string | null>(null);
  const [workflowJson, setWorkflowJson] = useState<WorkflowJSON | null>(null);
  const [workflowError, setWorkflowError] = useState<string | null>(null);
  const [modal, setModal] = useState<'add' | 'transfer' | 'request' | null>(null);
  const [saving, setSaving] = useState(false);
  const defaultTab: DrawerTab = target.type === 'workflow' ? 'flow' : target.type === 'skill' ? 'files' : 'overview';
  const [tab, setTab] = useState<DrawerTab>(initialTab ?? defaultTab);

  const hubListed = Boolean(entry && entry.source !== 'local');
  const hubId = entry?.id ?? target.id;
  const runtimeId = target.id;

  useEffect(() => { setEntry(target.entry ?? null); }, [target.entry]);

  // A capability page knows the plugin by its own id: find its hub row, if the hub lists it.
  useEffect(() => {
    if (target.entry !== undefined) return undefined;
    let cancelled = false;
    hubAPI.catalog({ q: target.id, type: target.type, includeLocal: true })
      .then((res) => {
        if (cancelled) return;
        const rows = Array.isArray(res.data) ? res.data : [];
        setEntry(rows.find((row) => row.type === target.type && (row.access?.runtimeId ?? row.id) === target.id) ?? null);
      })
      .catch(() => undefined);
    return () => { cancelled = true; };
  }, [target.entry, target.id, target.type]);

  const loadView = useCallback(async () => {
    try {
      const res = await pluginAccessAPI.plugin(target.type, runtimeId);
      setView(res.data);
      setViewError(null);
    } catch (error) {
      setViewError(extractErrorMessage(error, ''));
    }
  }, [runtimeId, target.type]);

  useEffect(() => { void loadView(); }, [loadView]);

  useEffect(() => {
    setManifest(null);
    if (!hubListed) return undefined;
    let cancelled = false;
    hubAPI.get(target.type, hubId).then((res) => { if (!cancelled) setManifest(res.data); }).catch(() => undefined);
    return () => { cancelled = true; };
  }, [hubId, hubListed, target.type]);

  const openFile = useCallback(async (path: string) => {
    try {
      const res = await hubAPI.fileContent(target.type, hubId, path);
      setContent(res.data);
    } catch (error) {
      setFilesError(t('drawer.loadFailed', { message: extractErrorMessage(error, '') }));
    }
  }, [hubId, t, target.type]);

  // The files load when their tab is first opened.
  useEffect(() => {
    if (tab !== 'files' || !hubListed || files !== null) return undefined;
    let cancelled = false;
    hubAPI.files(target.type, hubId)
      .then((res) => {
        if (cancelled) return;
        const list = flatten(res.data);
        setFiles(list);
        const first = list.find((file) => file.previewable && (file.path === 'SKILL.md' || file.path === 'workflow.json'))
          ?? list.find((file) => file.previewable);
        if (first) void openFile(first.path);
      })
      .catch((error) => {
        if (!cancelled) {
          setFiles([]);
          setFilesError(t('drawer.loadFailed', { message: extractErrorMessage(error, '') }));
        }
      });
    return () => { cancelled = true; };
  }, [files, hubId, hubListed, openFile, t, tab, target.type]);

  useEffect(() => {
    // 流程图 draws it; 依赖 and 访问授权 need what its nodes call (a personal workflow has no manifest).
    if (!['flow', 'deps', 'access'].includes(tab) || target.type !== 'workflow' || workflowJson || workflowError) return undefined;
    let cancelled = false;
    const load = hubListed
      ? hubAPI.fileContent('workflow', hubId, 'workflow.json').then((res) => JSON.parse(res.data.content) as WorkflowJSON)
      : workflowAPI.get(runtimeId).then((res) => res.data.workflowJson);
    load
      .then((json) => { if (!cancelled) setWorkflowJson(json); })
      .catch((error) => { if (!cancelled) setWorkflowError(t('drawer.loadFailed', { message: extractErrorMessage(error, '') })); });
    return () => { cancelled = true; };
  }, [hubId, hubListed, runtimeId, t, tab, target.type, workflowError, workflowJson]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && modal === null) onClose();
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [modal, onClose]);

  // The flow tab marks each node with the viewer's access to what it calls (the v0.5 prototype).
  const flowDeps = useMemo(() => (workflowJson ? flowNodeDeps(workflowJson) : null), [workflowJson]);

  // What it calls: the manifest's skills and tools, and for a workflow what its nodes name (by the ids the run checks).
  const deps = useMemo<PluginDependency[]>(() => {
    const list: PluginDependency[] = [
      ...(manifest?.dependencies?.skills ?? []).map((id) => ({ type: 'skill' as const, id })),
      ...(manifest?.dependencies?.tools ?? []).map((id) => ({ type: 'tool' as const, id })),
      ...Object.values(flowDeps ?? {}).flatMap((node) => node.deps),
    ];
    return list.filter((dep, index) => list.findIndex((other) => other.type === dep.type && other.id === dep.id) === index);
  }, [flowDeps, manifest]);
  const [flowLevels, setFlowLevels] = useState<Record<string, AccessLevel> | null>(null);
  useEffect(() => {
    setFlowLevels(null);
    if (!flowDeps) return undefined;
    let cancelled = false;
    const byType = new Map<string, string[]>();
    Object.values(flowDeps).forEach(({ deps }) => deps.forEach((dep) => {
      const ids = byType.get(dep.type) ?? [];
      if (!ids.includes(dep.id)) byType.set(dep.type, [...ids, dep.id]);
    }));
    Promise.all(Array.from(byType.entries()).map(([type, ids]) => pluginAccessAPI.summaries(type, ids).then((res) => {
      if (!res.data.enabled) throw new Error('plugin rules off');
      const items = res.data.items ?? {};
      return ids.map((id) => [`${type}:${id}`, items[id]?.level ?? 'none'] as const);
    })))
      .then((lists) => { if (!cancelled) setFlowLevels(Object.fromEntries(lists.flat())); })
      // No marks rather than wrong ones.
      .catch(() => undefined);
    return () => { cancelled = true; };
  }, [flowDeps]);
  const flowNotes = useMemo(
    () => (flowDeps && flowLevels && ready ? flowNodeNotes(t, flowDeps, flowLevels) : undefined),
    [flowDeps, flowLevels, ready, t],
  );

  const [depLevels, setDepLevels] = useState<Record<string, { level: AccessLevel; name?: string }>>({});
  useEffect(() => {
    if (tab !== 'deps' || deps.length === 0) return undefined;
    let cancelled = false;
    const byType = new Map<string, string[]>();
    deps.forEach((dep) => byType.set(dep.type, [...(byType.get(dep.type) ?? []), dep.id]));
    Promise.all(Array.from(byType.entries()).map(([type, ids]) => pluginAccessAPI.summaries(type, ids)
      .then((res) => Object.entries(res.data.items ?? {}).map(([id, summary]) => [`${type}:${id}`, { level: summary.level }] as const))
      .catch(() => [])))
      .then((lists) => { if (!cancelled) setDepLevels(Object.fromEntries(lists.flat())); });
    return () => { cancelled = true; };
  }, [deps, tab]);

  if (!ready) return null;

  const ownership = view?.ownership ?? entry?.access?.ownership ?? 'official';
  const personal = ownership === 'personal';
  const canManage = Boolean(view?.canManage);
  const isOwner = Boolean(view?.isOwner);
  const typeLabel = target.typeLabel ?? t(`types.${target.type}`);
  const installed = !entry || entry.state !== 'available';
  // An admin's own level on an official plugin says nothing (they manage it): file it as the hub does.
  const myLevel: AccessLevel = entry?.access?.shownLevel
    ?? (view && admin && view.ownership === 'official' && view.level === 'edit' ? 'use' : view?.level ?? 'none');
  const editable = personal && !view?.hasCode && (target.type === 'skill' || target.type === 'agent');

  const rows: GrantRow[] = view
    ? (view.grants && view.grants.length > 0)
      ? view.grants.map((grant) => ({ ...grant }))
      : view.everyoneByDefault
        ? [{ subject: { kind: 'all' }, level: 'use', label: t('roles.all'), inactive: false, members: 0, virtual: true }]
        : []
    : [];
  const pendingShares = (view?.pending ?? []).filter((request) => request.kind === 'share' && request.status === 'pending').length;
  // An owner's next share would replace the one waiting for an admin (and drop whom it adds): they withdraw it first.
  const shareLocked = !admin && pendingShares > 0;
  const tabs: DrawerTab[] = target.type === 'workflow'
    ? ['overview', 'flow', 'files', 'deps', 'access', 'versions']
    : ['overview', 'files', 'deps', 'access', 'versions'];

  const strip = (row: GrantRow): Grant => ({ subject: row.subject.kind === 'all' ? { kind: 'all' } : row.subject, level: row.level });

  /** Saves the whole list; a share that needs an admin comes back pending. */
  const save = async (grants: Grant[], done: string): Promise<boolean> => {
    setSaving(true);
    try {
      // A member's list is their sharing: the server keeps the admins' denials and refuses one sent by a member.
      const sent = admin ? grants : grants.filter((grant) => grant.level !== 'deny');
      const res = await pluginAccessAPI.setGrants(target.type, runtimeId, sent);
      toast.success(res.data.status === 'pending' ? t('access.submitted') : done);
      await loadView();
      notifyPluginAccessChanged();
      onChanged?.();
      return true;
    } catch (error) {
      toast.error(t('requests.failed'), extractErrorMessage(error, ''));
      return false;
    } finally {
      setSaving(false);
    }
  };

  const changeLevel = (row: GrantRow, level: GrantLevel) => {
    const key = subjectKey(row.subject);
    void save(rows.map((item) => (subjectKey(item.subject) === key ? { ...strip(item), level } : strip(item))), t('access.tierChanged', { level: levelLabel(t, level) }));
  };

  const revoke = (row: GrantRow) => {
    const key = subjectKey(row.subject);
    void save(rows.filter((item) => subjectKey(item.subject) !== key).map(strip), t('access.revoked'));
  };

  const addGrant = async (result: AddGrantResult) => {
    const key = subjectKey(result.subject);
    const next = rows.some((item) => subjectKey(item.subject) === key)
      ? rows.map((item) => (subjectKey(item.subject) === key ? { subject: result.subject, level: result.level } : strip(item)))
      : [...rows.map(strip), { subject: result.subject, level: result.level }];
    const saved = await save(next, result.deps.length > 0 ? t('addGrant.savedDeps', { count: result.deps.length }) : t('access.saved'));
    if (!saved) return;
    if (result.deps.length > 0) {
      try {
        await pluginAccessAPI.batch(result.deps, result.subject, 'use', 'raise');
        notifyPluginAccessChanged();
      } catch (error) {
        toast.error(t('requests.failed'), extractErrorMessage(error, ''));
      }
    }
    setModal(null);
  };

  const use = () => {
    startPluginUse({ type: target.type, id: runtimeId, name: target.name }, t, navigate)
      .then(() => toast.success(t('use.toast', { name: target.name })))
      .catch((error) => toast.error(t('use.failed'), extractErrorMessage(error, '')));
  };

  const accessForActions = {
    level: myLevel,
    ownership,
    isOwner,
    canManage,
    requested: Boolean(view?.requested),
  } as const;

  const sections: Array<{ id: 'role' | 'group' | 'user'; items: GrantRow[] }> = [
    { id: 'role', items: rows.filter((row) => row.subject.kind === 'all' || row.subject.kind === 'role') },
    { id: 'group', items: rows.filter((row) => row.subject.kind === 'group') },
    { id: 'user', items: rows.filter((row) => row.subject.kind === 'user') },
  ];

  const riskLevel = manifest?.risk?.level || entry?.riskLevel || view?.risk || '';
  const perms = manifest?.permissions;
  const permBadges = perms ? [
    ...(perms.network ? [t('drawer.perm.network')] : []),
    ...(perms.shell ? [t('drawer.perm.shell')] : []),
    ...(perms.filesystem && perms.filesystem !== 'none' ? [t('drawer.perm.filesystem', { value: perms.filesystem })] : []),
    ...(perms.tools ?? []).map((name) => t('drawer.perm.tool', { name })),
  ] : [];
  const localTarget = localPage(target.type, runtimeId);

  const info = (label: string, value: ReactNode, mono = false) => (
    <div className="min-w-0">
      <div className="text-xs text-slate-500">{label}</div>
      <div className={mono ? 'break-all font-mono text-xs text-slate-900' : 'break-words text-slate-900'}>{value}</div>
    </div>
  );

  return (
    <div
      className="fixed inset-0 z-[60] flex justify-end bg-slate-900/[0.34]"
      onMouseDown={(event) => { if (event.target === event.currentTarget) onClose(); }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label={target.name}
        data-testid="plugin-drawer"
        className="flex h-full w-[780px] max-w-[96vw] flex-col border-l border-gray-200 bg-white shadow-[0_12px_32px_rgb(15_23_42/0.14)] max-md:max-w-full"
      >
        <div className="flex shrink-0 items-start justify-between gap-3 border-b border-gray-200 px-5 py-4 max-md:px-4">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="m-0 break-words text-base font-semibold text-slate-900">{target.name}</h2>
              {stateBadge ?? <StateBadge t={t} state={entry?.state} />}
              <span className={`${SQUARE} ${NEUTRAL_SQUARE}`}>{typeLabel}</span>
              <span className={`${SQUARE} ${NEUTRAL_SQUARE}`}>{personal ? t('drawer.personal') : t('drawer.official')}</span>
            </div>
            {(target.description ?? entry?.description) && (
              <p className="m-0 mt-[3px] text-[12.5px] text-slate-500">{target.description ?? entry?.description}</p>
            )}
          </div>
          <button type="button" className={`${ICON_BTN} -mr-2 -mt-1`} aria-label={t('drawer.close')} title={t('drawer.close')} onClick={onClose}>
            <X className="h-[18px] w-[18px]" />
          </button>
        </div>

        <div className="flex shrink-0 flex-wrap items-center justify-between gap-2.5 border-b border-gray-200 px-5 max-md:px-4">
          <div className="flex flex-wrap items-center gap-1" role="tablist" aria-label={t('drawer.tabsLabel')}>
            {tabs.map((id) => (
              <button
                key={id}
                type="button"
                role="tab"
                aria-selected={tab === id}
                onClick={() => setTab(id)}
                className={`-mb-px border-b-2 px-3 py-2.5 text-[13.5px] transition-colors ${tab === id ? 'border-red-600 font-medium text-slate-900' : 'border-transparent text-slate-500 hover:text-slate-900'}`}
              >
                {id === 'access' && personal ? t('drawer.tabs.share') : t(`drawer.tabs.${id}`)}
              </button>
            ))}
          </div>
          {view && (
            <div className="py-1.5">
              <PluginRowActions
                t={t}
                access={accessForActions}
                admin={admin}
                installed={installed}
                compact
                hubActions={hubActions}
                onOpenAccess={() => setTab('access')}
                onUse={use}
                onRequest={() => setModal('request')}
              />
            </div>
          )}
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4 text-[13px] text-slate-900 max-md:px-4">
          {tab === 'overview' && (
            <>
              <div className="mb-3.5 grid grid-cols-2 gap-3 rounded-[10px] border border-gray-200 bg-slate-50 p-3.5 max-md:grid-cols-1">
                {info(t('drawer.id'), entry?.id ?? target.id, true)}
                {info(t('drawer.typeOwnership'), `${typeLabel} · ${personal ? t('drawer.personal') : t('drawer.official')}`)}
                {info(t('drawer.tag'), entry?.tags?.length ? entry.tags.join(', ') : '-')}
                {info(t('drawer.useCase'), entry?.useCases?.length ? entry.useCases.join(', ') : '-')}
                {info(t('drawer.trust'), [entry?.trust || (personal ? 'local' : 'official'), manifest?.author || (personal ? view?.ownerName : '')].filter(Boolean).join(' · '))}
                {info(t('drawer.manifest'), entry?.manifestPath || '-', true)}
              </div>

              {target.type === 'component' && (manifest?.components?.length ?? 0) > 0 && (
                <div className="mb-3.5">
                  <div className="mb-2 text-xs font-medium text-slate-500">{t('drawer.suiteItems')}</div>
                  <div className="flex flex-col gap-1.5">
                    {manifest?.components?.map((item) => (
                      <div key={`${item.type}:${item.id}`} className="flex items-center justify-between gap-2 rounded-lg border border-gray-200 bg-slate-50 px-3 py-2">
                        <span className="min-w-0 truncate font-mono text-[13px]">{item.id}</span>
                        <span className={`${SQUARE} ${NEUTRAL_SQUARE}`}>{t(`types.${item.type}`)}</span>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              <div className={INFO_BANNER} data-testid="drawer-my-access">
                <strong>{t('drawer.myAccess')}</strong>
                {view ? `${levelLabel(t, myLevel)}（${view.source || t('hub.notOpened')}）` : viewError ?? t('drawer.loading')}
              </div>

              <div className="rounded-[10px] border border-gray-200 bg-white p-3.5">
                <div className="mb-2 flex items-center justify-between gap-2">
                  <span className="text-[13px] font-semibold">{t('drawer.riskTitle')}</span>
                  <span className={`${PILL} ${RISK_TONE[riskLevel] ?? NEUTRAL_PILL}`}>{t(`drawer.risk.${RISK_TONE[riskLevel] ? riskLevel : 'unknown'}`)}</span>
                </div>
                <div className="mb-2 text-xs text-slate-500">{t('drawer.riskHint')}</div>
                <div className="flex flex-wrap gap-1.5 font-mono">
                  {permBadges.length > 0
                    ? permBadges.map((badge) => <span key={badge} className={`${SQUARE} ${NEUTRAL_SQUARE}`}>{badge}</span>)
                    : <span className="font-sans text-xs text-slate-500">{t('drawer.perm.none')}</span>}
                </div>
              </div>
            </>
          )}

          {tab === 'flow' && (
            <div className="overflow-hidden rounded-[10px] border border-gray-200 bg-slate-50">
              <div className="flex items-center gap-2 border-b border-gray-200 bg-white px-3.5 py-[9px] text-[13px] text-slate-600">
                <GitBranch className="h-[15px] w-[15px]" />
                <span>{t('drawer.flowTitle')}</span>
              </div>
              <div className="h-[440px] max-md:h-[360px]">
                {workflowJson ? (
                  <Suspense fallback={<div className="flex h-full items-center justify-center"><LoadingSpinner /></div>}>
                    <FlowCanvas workflowJson={workflowJson} editable={false} nodeNotes={flowNotes} />
                  </Suspense>
                ) : workflowError ? (
                  <div className="flex h-full items-center justify-center px-4 text-center text-[13px] text-red-600">{workflowError}</div>
                ) : (
                  <div className="flex h-full items-center justify-center"><LoadingSpinner /></div>
                )}
              </div>
            </div>
          )}

          {tab === 'files' && (hubListed ? (
            <div className="grid min-h-[360px] grid-cols-[220px_minmax(0,1fr)] overflow-hidden rounded-[10px] border border-gray-200 max-sm:grid-cols-1">
              <div className="overflow-y-auto border-r border-gray-200 bg-slate-50 p-2 max-sm:max-h-[150px] max-sm:border-b max-sm:border-r-0">
                <div className="px-2 pb-1.5 pt-1 text-[11.5px] font-medium text-slate-500">{t('drawer.filesTitle')}</div>
                {files === null ? <div className="p-2"><LoadingSpinner /></div> : files.map((file) => (
                  <button
                    key={file.path}
                    type="button"
                    disabled={!file.previewable}
                    onClick={() => void openFile(file.path)}
                    title={file.path}
                    className={`mb-0.5 flex w-full items-center gap-2 rounded-lg px-[9px] py-[7px] text-left text-[13px] text-slate-900 hover:bg-slate-100 disabled:cursor-not-allowed disabled:opacity-40 ${content?.path === file.path ? 'bg-slate-200 font-medium' : ''}`}
                  >
                    <FileText className="h-3.5 w-3.5 shrink-0 text-slate-500" />
                    <span className="truncate font-mono text-[12.5px]">{file.path}</span>
                  </button>
                ))}
              </div>
              <div className="flex min-w-0 flex-col bg-white">
                <div className="border-b border-gray-200 bg-slate-50 px-3 py-2 font-mono text-xs text-slate-500">
                  {content ? t('drawer.bytes', { path: content.path, size: content.size }) : (filesError ?? t('drawer.selectFile'))}
                </div>
                {content && (
                  <pre className="m-0 flex-1 overflow-auto whitespace-pre-wrap break-words px-3.5 py-3 font-mono text-xs leading-relaxed text-slate-900">{content.content}</pre>
                )}
              </div>
            </div>
          ) : (
            <div className={INFO_BANNER}>
              {t('drawer.localFiles')}
              {localTarget && (
                <div className="mt-2">
                  <button type="button" className={BTN_SM} onClick={() => { onClose(); navigate(localTarget); }}>
                    <ExternalLink className="h-[13px] w-[13px]" />
                    {t('drawer.openLocal')}
                  </button>
                </div>
              )}
            </div>
          ))}

          {tab === 'deps' && (
            <>
              {deps.length > 0 ? (
                <div className="mb-3.5">
                  <div className="mb-2 text-[12.5px] font-medium text-slate-500">{t('drawer.depsTitle')}</div>
                  {deps.map((dep) => {
                    const level = depLevels[`${dep.type}:${dep.id}`]?.level;
                    return (
                      <div key={`${dep.type}:${dep.id}`} className="mb-1.5 flex items-center justify-between gap-2.5 rounded-[9px] border border-gray-200 bg-slate-50 px-3 py-2.5">
                        <div className="min-w-0">
                          <div className="flex flex-wrap items-center gap-1.5 text-[13.5px] font-medium">
                            <span className="truncate">{dep.id}</span>
                            <span className={`${SQUARE} ${NEUTRAL_SQUARE}`}>{t(`types.${dep.type}`)}</span>
                          </div>
                          <div className="font-mono text-[11.5px] text-slate-500">{dep.id}</div>
                        </div>
                        {level && (
                          <span className={`${PILL} ${RANK[level] >= RANK.use ? TONE.green : TONE.amber}`}>
                            {t('drawer.depAccess', { level: levelLabel(t, level) })}
                          </span>
                        )}
                      </div>
                    );
                  })}
                </div>
              ) : (
                <p className="mb-3 mt-0 text-[13px] text-slate-500">{t('drawer.noDeps')}</p>
              )}
              <pre className={JSON_BOX}>{JSON.stringify({ dependencies: manifest?.dependencies ?? {} }, null, 2)}</pre>
            </>
          )}

          {tab === 'access' && (
            <>
              <div className={INFO_BANNER}>
                {personal ? (
                  <Trans t={t} i18nKey="access.ownerBanner" values={{ owner: view?.ownerName || t('ownership.someone') }} components={{ strong: <strong /> }} />
                ) : (
                  <Trans t={t} i18nKey="access.officialBanner" components={{ strong: <strong /> }} />
                )}
              </div>
              {pendingShares > 0 && (
                <div className={`${INFO_BANNER} border-amber-200 bg-amber-50 text-slate-900`}>
                  {t(shareLocked ? 'access.pendingShareLocked' : 'access.pendingShare', { count: pendingShares })}
                </div>
              )}
              {!view && <div className="py-6 text-center text-slate-500">{viewError ?? t('drawer.loading')}</div>}
              {view && !canManage && <p className="m-0 text-[13px] text-slate-500">{t('access.readOnly')}</p>}
              {view && canManage && (
                <>
                  <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                    <span className="text-[13px] font-medium">{t('access.configured', { count: rows.filter((row) => !row.virtual).length })}</span>
                    <div className="flex flex-wrap gap-2">
                      {admin && (
                        <button type="button" className={BTN_SM} onClick={() => { onClose(); navigate('/settings/account'); }}>
                          <UserCog className="h-[13px] w-[13px]" />
                          {t('access.manageRoles')}
                        </button>
                      )}
                      {personal && isOwner && (
                        <button type="button" className={BTN_SM} onClick={() => setModal('transfer')}>{t('access.transfer')}</button>
                      )}
                      <button type="button" className={BTN_SM_PRIMARY} disabled={saving || shareLocked} onClick={() => setModal('add')}>
                        <Plus className="h-3.5 w-3.5" />
                        {t('access.add')}
                      </button>
                    </div>
                  </div>

                  {rows.length === 0 ? (
                    <div className="rounded-[10px] border border-dashed border-gray-300 p-[26px] text-center text-[13px] text-slate-500">{t('access.empty')}</div>
                  ) : sections.filter((section) => section.items.length > 0).map((section) => (
                    <div key={section.id} className="mb-3.5">
                      <div className="mb-1.5 text-xs font-medium text-slate-500">{t(`access.sections.${section.id}`)}</div>
                      {section.items.map((row) => {
                        const title = subjectName(t, row.subject, row.label);
                        // An admin's denial is theirs to lift: an owner sees it, and shares around it.
                        const fixed = !admin && row.level === 'deny';
                        return (
                          <div key={subjectKey(row.subject)} className="mb-1.5 flex items-center justify-between gap-2.5 rounded-[9px] border border-gray-200 bg-white px-3 py-2.5" data-testid={`grant-row-${subjectKey(row.subject)}`}>
                            <div className="min-w-0">
                              <div className="truncate text-[13.5px] font-medium">
                                {title}
                                {row.inactive && <span className="ml-1 text-xs font-normal text-slate-500">{t('scope.inactive')}</span>}
                              </div>
                              <div className="text-xs text-slate-500">
                                {row.virtual ? t('access.byDefault') : t('access.covered', { count: row.members })}
                              </div>
                            </div>
                            <div className="flex shrink-0 items-center gap-1.5">
                              <select
                                className={INPUT_SM}
                                aria-label={t('access.levelOf', { name: title })}
                                value={row.level}
                                disabled={saving || shareLocked || fixed}
                                onChange={(event) => changeLevel(row, event.target.value as GrantLevel)}
                              >
                                {(admin || row.level === 'deny') && <option value="deny" disabled={!admin}>{t('level.denyExplicit')}</option>}
                                <option value="view">{t('level.view')}</option>
                                <option value="use">{t('level.use')}</option>
                                <option value="edit" disabled={!editable}>{editable ? t('level.edit') : t('access.editDisabled')}</option>
                              </select>
                              {!fixed && (
                                <button
                                  type="button"
                                  className={BTN_XS_DANGER}
                                  title={t('access.revoke')}
                                  aria-label={t('access.revokeOf', { name: title })}
                                  disabled={saving || shareLocked}
                                  onClick={() => revoke(row)}
                                >
                                  <Trash2 className="h-3 w-3" />
                                </button>
                              )}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  ))}
                </>
              )}
            </>
          )}

          {tab === 'versions' && (
            <pre className={JSON_BOX}>{JSON.stringify({
              bundledVersion: entry?.version ?? null,
              installedVersion: entry?.installedVersion ?? null,
              source: entry?.source ?? null,
              installPath: entry?.installPath ?? null,
            }, null, 2)}</pre>
          )}
        </div>

        <div className="flex shrink-0 items-center justify-end gap-2 border-t border-gray-200 bg-slate-50 px-5 py-3 max-md:px-4">
          <button type="button" className={BTN} onClick={onClose}>{t('drawer.close')}</button>
        </div>
      </div>

      {modal === 'add' && view && (
        <AddGrantModal
          t={t}
          view={view}
          name={target.name}
          admin={admin}
          deps={deps}
          existing={rows.filter((row) => !row.virtual).map((row) => subjectKey(row.subject))}
          onClose={() => setModal(null)}
          onSubmit={addGrant}
        />
      )}
      {modal === 'transfer' && view && (
        <TransferModal
          t={t}
          type={target.type}
          id={runtimeId}
          name={target.name}
          ownerId={view.ownerId}
          onClose={() => setModal(null)}
          onSent={() => {
            setModal(null);
            void loadView();
            notifyPluginAccessChanged();
          }}
        />
      )}
      {modal === 'request' && (
        <RequestUseDialog
          type={target.type}
          id={runtimeId}
          name={target.name}
          onClose={() => setModal(null)}
          onSent={() => {
            void loadView();
            onChanged?.();
          }}
        />
      )}
    </div>
  );
}
