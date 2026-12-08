import { useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react';
import { AlertCircle, FileText, Loader2, X } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import type { HubFileNode, HubSceneSuite } from '@/api/hub';
import { sceneSuitesAPI, type SceneDetail, type SceneUpdateCheck } from '@/api/sceneSuites';
import ExtensionSlot from '@/components/extensions/ExtensionSlot';
import { PaneActiveContext } from '@/components/layout/PaneActiveContext';
import { sceneSuiteErrorMessage } from '@/utils/sceneSuites';
import { displayDescription, displayName, isInstalled, isUpdatable, type RunningOperation } from '../model';
import { StatusBadges } from './SceneCard';
import SceneMarkdown from './SceneMarkdown';
import SceneVersions from './SceneVersions';
import SceneWorkbench from './SceneWorkbench';

export type DrawerTab = 'detail' | 'workbench';
export type DetailTab = 'overview' | 'files' | 'deps' | 'permissions' | 'versions';
const DETAIL_TABS: DetailTab[] = ['overview', 'files', 'deps', 'permissions', 'versions'];

function flattenFiles(node: HubFileNode | null): HubFileNode[] {
  if (!node) return [];
  const result: HubFileNode[] = [];
  const walk = (current: HubFileNode) => {
    if (current.type === 'file') result.push(current);
    current.children?.forEach(walk);
  };
  walk(node);
  // README first, then the manifests, then the rest by path.
  const rank = (file: HubFileNode) => (file.path === 'README.md' ? 0 : file.path === 'manifest.json' ? 1 : file.path === 'component.json' ? 2 : 3);
  return result.sort((a, b) => rank(a) - rank(b) || a.path.localeCompare(b.path));
}

function JsonBlock({ value }: { value: unknown }) {
  return (
    <pre className="overflow-auto rounded-lg border border-gray-200 bg-gray-50 p-4 font-mono text-xs leading-5 text-gray-800">
      {JSON.stringify(value, null, 2)}
    </pre>
  );
}

function Info({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="space-y-1">
      <p className="text-xs text-gray-500">{label}</p>
      <div className="text-sm text-gray-900">{children}</div>
    </div>
  );
}

function FilesTab({ suiteId, readme }: { suiteId: string; readme?: string | null }) {
  const { t } = useTranslation('sceneSuites');
  const [files, setFiles] = useState<HubFileNode[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [content, setContent] = useState<string | null>(null);
  const [raw, setRaw] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    sceneSuitesAPI.files(suiteId)
      .then(({ data }) => {
        if (cancelled) return;
        const list = flattenFiles(data);
        setFiles(list);
        setSelected(list[0]?.path ?? null);
      })
      .catch((err) => { if (!cancelled) setError(sceneSuiteErrorMessage(err, '') || 'load'); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [suiteId]);

  useEffect(() => {
    if (!selected) return;
    let cancelled = false;
    setContent(null);
    setError(null);
    if (selected === 'README.md' && readme != null) {
      setContent(readme);
      return () => { cancelled = true; };
    }
    const file = files.find((item) => item.path === selected);
    if (file && !file.previewable) {
      setError('');
      return () => { cancelled = true; };
    }
    sceneSuitesAPI.fileContent(suiteId, selected)
      .then(({ data }) => { if (!cancelled) setContent(data.content); })
      .catch((err) => { if (!cancelled) setError(sceneSuiteErrorMessage(err, '')); });
    return () => { cancelled = true; };
  }, [files, readme, selected, suiteId]);

  if (loading) return <Loader2 className="h-4 w-4 animate-spin text-gray-400" />;
  if (files.length === 0) return <p className="text-sm text-gray-500">{error || t('files.empty')}</p>;
  const isReadme = selected === 'README.md';
  return (
    <div className="grid min-h-[360px] grid-cols-1 gap-4 md:grid-cols-[220px_1fr]">
      <ul className="space-y-0.5 overflow-y-auto md:max-h-[60vh]">
        {files.map((file) => (
          <li key={file.path}>
            <button
              type="button"
              onClick={() => { setSelected(file.path); setRaw(false); }}
              className={`flex w-full items-center gap-2 rounded-md px-2.5 py-2 text-left text-sm ${selected === file.path ? 'bg-gray-100 font-medium text-gray-900' : 'text-gray-600 hover:bg-gray-50'}`}
            >
              <FileText className="h-3.5 w-3.5 shrink-0 text-gray-400" aria-hidden="true" />
              <span className="truncate">{file.path}</span>
            </button>
          </li>
        ))}
      </ul>
      <div className="min-w-0 rounded-lg border border-gray-200 p-4">
        <div className="mb-3 flex items-center justify-between gap-2 text-xs text-gray-500">
          <span className="truncate">{selected}</span>
          {isReadme && content != null && (
            <button type="button" onClick={() => setRaw((current) => !current)} className="font-medium text-gray-600 hover:text-gray-900">
              {raw ? t('files.viewRendered') : t('files.viewRaw')}
            </button>
          )}
        </div>
        {error !== null ? <p className="text-sm text-gray-500">{error || t('files.notViewable')}</p>
          : content == null ? <Loader2 className="h-4 w-4 animate-spin text-gray-400" />
            : isReadme && !raw ? <SceneMarkdown content={content} />
              : <pre className="max-h-[60vh] overflow-auto whitespace-pre-wrap break-words font-mono text-xs leading-5 text-gray-800">{content}</pre>}
      </div>
    </div>
  );
}

/**
 * One right-hand drawer for a scene: 详情 (overview, files, dependencies,
 * permissions, versions) and 工作台 (the Rex conversation that configures it),
 * switched at the top without changing the drawer's width.
 */
export default function SceneDrawer({ suite, zh, tab, detailTab, running, onTabChange, onDetailTabChange, onClose, onInstall, onUpdate, onUse, onChanged }: {
  suite: HubSceneSuite;
  zh: boolean;
  tab: DrawerTab;
  detailTab: DetailTab;
  running: RunningOperation | null;
  onTabChange: (tab: DrawerTab) => void;
  onDetailTabChange: (tab: DetailTab) => void;
  onClose: () => void;
  onInstall: (suite: HubSceneSuite) => void;
  onUpdate: (suite: HubSceneSuite) => void;
  onUse: (suite: HubSceneSuite) => void;
  onChanged: () => void;
}) {
  const { t } = useTranslation('sceneSuites');
  const [detail, setDetail] = useState<SceneDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [check, setCheck] = useState<SceneUpdateCheck | null>(null);
  const installed = isInstalled(suite);
  const updatable = isUpdatable(suite);
  const operationRunning = running?.status === 'running';

  const load = useCallback(async () => {
    try {
      const { data } = await sceneSuitesAPI.detail(suite.id);
      setDetail(data);
      setError(null);
    } catch (err) {
      setError(sceneSuiteErrorMessage(err, '') || 'failed');
    }
    if (updatable) {
      try {
        setCheck((await sceneSuitesAPI.updateCheck(suite.id)).data);
      } catch {
        setCheck(null);
      }
    } else {
      setCheck(null);
    }
  }, [suite.id, updatable]);

  // The suite's listing changes with every operation: read the detail again then.
  useEffect(() => { void load(); }, [load, suite.state, suite.installedVersion, suite.configState, suite.enabled]);

  // Escape closes the drawer of the tab on screen only (hidden tabs stay mounted).
  const paneActive = useContext(PaneActiveContext);
  useEffect(() => {
    if (!paneActive) return undefined;
    const onKey = (event: KeyboardEvent) => { if (event.key === 'Escape') onClose(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose, paneActive]);

  const actionButtons = useMemo(() => {
    const buttons: ReactNode[] = [];
    const base = 'rounded-lg px-3 py-1.5 text-sm font-semibold disabled:cursor-not-allowed disabled:opacity-50';
    if (operationRunning) return buttons;
    if (detailTab === 'versions' && updatable) {
      buttons.push(
        <button
          key="update"
          type="button"
          className={`${base} bg-gray-900 text-white hover:bg-gray-800`}
          disabled={!suite.canMaintain || (check !== null && !check.ok)}
          title={check && !check.ok ? check.message ?? undefined : undefined}
          onClick={() => onUpdate(suite)}
        >
          {t('actions.update')}
        </button>,
      );
    } else if (!installed) {
      buttons.push(
        <button key="install" type="button" className={`${base} bg-gray-900 text-white hover:bg-gray-800`} disabled={!suite.canMaintain} onClick={() => onInstall(suite)}>
          {t('actions.install')}
        </button>,
      );
    } else if (suite.configured === false) {
      buttons.push(
        <button key="configure" type="button" className={`${base} bg-gray-900 text-white hover:bg-gray-800`} disabled={!suite.canMaintain} onClick={() => onTabChange('workbench')}>
          {t('actions.configure')}
        </button>,
      );
    } else if (suite.enabled !== false) {
      buttons.push(
        <button key="use" type="button" className={`${base} bg-gray-900 text-white hover:bg-gray-800`} onClick={() => onUse(suite)}>
          {t('actions.use')}
        </button>,
      );
    }
    return buttons;
  }, [check, detailTab, installed, onInstall, onTabChange, onUpdate, onUse, operationRunning, suite, t, updatable]);

  const name = displayName(suite, zh);
  return (
    <>
      <div className="fixed inset-0 z-40 bg-black/30" onClick={onClose} aria-hidden="true" />
      <aside
        role="dialog"
        aria-modal="true"
        aria-label={name}
        className="fixed bottom-0 right-0 top-0 z-50 flex w-[min(860px,100vw)] flex-col bg-white shadow-2xl"
      >
        <header className="relative flex h-14 shrink-0 items-center justify-center border-b border-gray-200 px-4">
          <div role="tablist" className="flex gap-6">
            {(['detail', 'workbench'] as const).map((item) => (
              <button
                key={item}
                role="tab"
                type="button"
                aria-selected={tab === item}
                onClick={() => onTabChange(item)}
                className={`h-14 border-b-2 px-1 text-sm ${tab === item ? 'border-red-600 font-semibold text-gray-900' : 'border-transparent text-gray-500 hover:text-gray-800'}`}
              >
                {item === 'detail' ? t('drawer.detail') : t('drawer.workbench')}
              </button>
            ))}
          </div>
          <button type="button" aria-label={t('drawer.close')} onClick={onClose} className="absolute right-4 rounded p-1 text-gray-400 hover:bg-gray-100 hover:text-gray-700">
            <X className="h-5 w-5" aria-hidden="true" />
          </button>
        </header>

        {tab === 'workbench' ? (
          <div className="min-h-0 flex-1">
            <SceneWorkbench key={suite.id} suite={suite} zh={zh} onConfigChanged={onChanged} />
          </div>
        ) : (
          <div className="min-h-0 flex-1 overflow-y-auto">
            <div className="border-b border-gray-100 px-6 pb-4 pt-5">
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-lg font-semibold text-gray-900">{name}</h2>
                <StatusBadges suite={suite} running={running} />
              </div>
              <p className="mt-2 text-sm text-gray-500">{displayDescription(suite, zh)}</p>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-gray-100 px-6 py-3">
              <div role="tablist" className="flex flex-wrap gap-1">
                {DETAIL_TABS.map((item) => (
                  <button
                    key={item}
                    role="tab"
                    type="button"
                    aria-selected={detailTab === item}
                    onClick={() => onDetailTabChange(item)}
                    className={`rounded-lg px-3 py-1.5 text-sm ${detailTab === item ? 'bg-gray-900 font-semibold text-white' : 'text-gray-600 hover:bg-gray-100'}`}
                  >
                    {t(`tabs.${item}`)}
                  </button>
                ))}
              </div>
              <div className="flex items-center gap-2">
                {actionButtons}
                <ExtensionSlot name="sceneSuites.detailActions" context={{ suite, detail }} />
              </div>
            </div>
            <div className="px-6 py-5">
              {error ? (
                <p className="flex items-center gap-2 text-sm text-red-600"><AlertCircle className="h-4 w-4" aria-hidden="true" />{error === 'failed' ? t('drawer.loadFailed') : error}</p>
              ) : !detail ? (
                <p className="flex items-center gap-2 text-sm text-gray-500"><Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />{t('drawer.loading')}</p>
              ) : detailTab === 'overview' ? (
                <div className="space-y-4">
                  <Info label={t('overview.id')}><span className="font-mono">{suite.id}</span></Info>
                  <Info label={t('overview.type')}>{t('overview.typeValue')}</Info>
                  <Info label={t('overview.category')}>{suite.category}</Info>
                  <Info label={t('overview.tags')}>{Object.values(detail.tagLabels).join('，') || '—'}</Info>
                  <Info label={t('overview.useCases')}>{Object.values(detail.useCaseLabels).join('，') || '—'}</Info>
                  <Info label={t('overview.trust')}>{suite.trust ?? '—'}</Info>
                  <Info label={t('overview.source')}>
                    {detail.sourceLabel}{suite.ownerName ? ` · ${t('overview.owner')} ${suite.ownerName}` : ''}
                  </Info>
                  {detail.manifestPath && <Info label={t('overview.manifest')}><span className="break-all font-mono text-xs">{detail.manifestPath}</span></Info>}
                  <div className="space-y-2">
                    <p className="text-xs text-gray-500">{t('overview.contents')}</p>
                    <p className="text-xs text-gray-500">{t('overview.contentsNote')}</p>
                    {detail.capabilities.filter((item) => item.recognized).length === 0 ? (
                      <p className="text-sm text-gray-500">{t('overview.noContents')}</p>
                    ) : detail.capabilities.filter((item) => item.recognized).map((item) => (
                      <div key={`${item.type}:${item.id}`} className="flex items-center justify-between rounded-lg border border-gray-200 bg-gray-50 px-3 py-2.5">
                        <span className="font-mono text-sm text-gray-800">{item.name ? `${item.name}（${item.id}）` : item.id}</span>
                        <span className="text-xs text-gray-500">{item.type === 'tool' ? 'Tool' : 'Agent'}{item.optional ? ` · ${t('overview.optional')}` : ''}</span>
                      </div>
                    ))}
                    {detail.capabilities.some((item) => !item.recognized) && (
                      <div className="flex flex-wrap gap-1.5 pt-1">
                        {detail.capabilities.filter((item) => !item.recognized).map((item) => (
                          <span key={`${item.type}:${item.id}`} className="rounded bg-gray-100 px-2 py-0.5 font-mono text-xs text-gray-600" title={t('overview.unconfirmed')}>
                            {item.id}
                          </span>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              ) : detailTab === 'files' ? (
                <>
                  {detail.readmeMissing && <p className="mb-3 text-xs text-amber-700">{t('files.readmeMissing')}</p>}
                  <FilesTab suiteId={suite.id} readme={detail.readme} />
                </>
              ) : detailTab === 'deps' ? (
                <JsonBlock value={detail.dependencies} />
              ) : detailTab === 'permissions' ? (
                <JsonBlock value={detail.permissions} />
              ) : (
                <SceneVersions
                  suite={suite}
                  detail={detail}
                  check={check}
                  onSavePrepared={async (values, secrets) => {
                    const target = check?.targetVersion ?? suite.version;
                    let latest: SceneUpdateCheck | null = null;
                    for (const [key, value] of Object.entries(secrets)) {
                      latest = (await sceneSuitesAPI.savePreparedSecret(suite.id, target, key, value)).data;
                    }
                    if (Object.keys(values).length > 0 || !latest) {
                      latest = (await sceneSuitesAPI.savePrepared(suite.id, target, values)).data;
                    }
                    setCheck(latest);
                  }}
                />
              )}
            </div>
          </div>
        )}
      </aside>
    </>
  );
}
