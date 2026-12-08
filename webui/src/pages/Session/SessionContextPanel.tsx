import { listProjectFolder, projectFileUrl, readProjectFile } from '@/api/projectContextFolder';
import { chooseLocalPath } from '@/api/projectPathPicker';
import { Fragment, Suspense, useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import {
  ArrowLeft, ChevronDown, Download, FileText, Folder, FolderPlus,
  Maximize2, RefreshCw, Search, SlidersHorizontal, Sparkles, X,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';

import {
  sessionApi,
  type SessionContextFile,
  type SessionContextRoot,
  type SessionContextRootNode,
  type SessionContextSkill,
  type SessionContextSnapshot,
} from '@/api/session';
import { formatBytes, type WorkspaceNode } from '@/api/workspace';
import {
  FilePreviewRenderer,
  PreviewModal,
  type PreviewFileAccess,
} from '@/components/common/FilePreview';
import LoadingSpinner from '@/components/common/LoadingSpinner';
import { TodoList } from '@/components/common/TodoList';
import { extractErrorMessage } from '@/utils/error';
import SessionDatasetSection from './SessionDatasetSection';

type FolderRow = SessionContextRoot & { referencePath?: string };

interface PreviewState {
  node: WorkspaceNode;
  fileAccess: PreviewFileAccess;
  content: string | null;
  truncated: boolean;
  previewLimitBytes: number | null;
  downloadUrl: string;
}

export interface SessionContextPanelProps {
  sessionId: string;
  cacheUsageContainerRef?: React.Ref<HTMLDivElement>;
  snapshot: SessionContextSnapshot | null;
  loading: boolean;
  loadingMore?: boolean;
  onLoadMore?: () => Promise<void> | void;
  error?: string | null;
  requestedResourceID?: string | null;
  onRequestedResourceConsumed?: () => void;
  onClose: () => void;
  onRefresh: () => Promise<void> | void;
  onFocusMessage: (messageId: string) => void;
}


function fileTimestamp(file: SessionContextFile): number {
  return file.modifiedAt || file.createdAt || 0;
}

function toWorkspaceNode(file: SessionContextFile): WorkspaceNode {
  return {
    name: file.displayName,
    path: file.resourceID,
    type: 'file',
    size: file.size ?? undefined,
    modified_at: file.modifiedAt ? file.modifiedAt / 1000 : undefined,
    is_text_file: file.isTextFile,
    // Uploads are typed by their content; agent outputs by their names, as before.
    mime_type: file.origin === 'user_upload' ? file.mimeType : undefined,
  };
}

function Section({
  title,
  count,
  icon,
  children,
  defaultOpen = Boolean(count),
  actions,
}: {
  title: string;
  count?: number;
  icon: React.ReactNode;
  children: React.ReactNode;
  defaultOpen?: boolean;
  actions?: (open: boolean, expand: () => void) => React.ReactNode;
}) {
  const [manualOpen, setManualOpen] = useState<boolean>();
  const open = manualOpen ?? defaultOpen;
  return (
    <section className="border-b border-ui-border last:border-b-0">
      <div className="flex items-center gap-2 px-3 py-2.5">
        <button
          type="button"
          aria-expanded={open}
          onClick={() => setManualOpen(!open)}
          className="flex min-w-0 flex-1 items-center gap-2 text-left"
        >
          <span className="text-ui-secondary">{icon}</span>
          <span className="truncate text-[13px] font-medium leading-5 text-ui-text">{title}</span>
          {typeof count === 'number' && (
            <span className="rounded bg-ui-subtle px-1.5 py-0.5 text-xs leading-4 text-ui-muted">
              {count}
            </span>
          )}
          <ChevronDown className={`ml-auto h-3.5 w-3.5 text-ui-muted transition-transform ${open ? 'rotate-180' : ''}`} />
        </button>
        {actions?.(open, () => setManualOpen(true))}
      </div>
      {open && <div className="px-3 pb-3">{children}</div>}
    </section>
  );
}

function EmptySection({ children }: { children: React.ReactNode }) {
  return <div className="rounded-lg px-3 py-3 text-center text-xs leading-5 text-ui-muted">{children}</div>;
}

export default function SessionContextPanel({
  sessionId,
  cacheUsageContainerRef,
  snapshot,
  loading,
  loadingMore = false,
  onLoadMore,
  error,
  requestedResourceID,
  onRequestedResourceConsumed,
  onClose,
  onRefresh,
  onFocusMessage,
}: SessionContextPanelProps) {
  const { t } = useTranslation('session');
  const [query, setQuery] = useState('');
  const [preview, setPreview] = useState<PreviewState | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [fullscreen, setFullscreen] = useState(false);
  const [root, setRoot] = useState<FolderRow | null>(null);
  const [rootPath, setRootPath] = useState('');
  const [rootItems, setRootItems] = useState<SessionContextRootNode[]>([]);
  const [rootLoading, setRootLoading] = useState(false);
  const [rootHasMore, setRootHasMore] = useState(false);
  const [rootNextOffset, setRootNextOffset] = useState<number | null>(null);
  const [showFolderInput, setShowFolderInput] = useState(false);
  const [folderPath, setFolderPath] = useState('');
  const [choosingFolder, setChoosingFolder] = useState(false);
  const [folderBusy, setFolderBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const scope = useMemo(() => ({ sessionId, active: true }), [sessionId]);
  const scopeRef = useRef(scope);
  scopeRef.current = scope;
  const navigationRef = useRef<AbortController | null>(null);
  const consumedResourceRef = useRef<string | null>(null);

  const cancelNavigation = useCallback(() => {
    navigationRef.current?.abort();
    navigationRef.current = null;
    setPreviewLoading(false);
    setRootLoading(false);
    setFullscreen(false);
    setActionError(null);
  }, []);

  const beginNavigation = useCallback(() => {
    if (scopeRef.current !== scope || !scope.active) return null;
    cancelNavigation();
    const controller = new AbortController();
    navigationRef.current = controller;
    return {
      signal: controller.signal,
      isCurrent: () => scopeRef.current === scope && scope.active
        && navigationRef.current === controller && !controller.signal.aborted,
    };
  }, [cancelNavigation, scope]);

  useEffect(() => {
    scope.active = true;
    consumedResourceRef.current = null;
    cancelNavigation();
    setPreview(null);
    setRoot(null);
    setRootPath('');
    setRootItems([]);
    setRootHasMore(false);
    setRootNextOffset(null);
    setChoosingFolder(false);
    setFolderBusy(false);
    setFolderPath('');
    setShowFolderInput(false);
    return () => {
      scope.active = false;
      navigationRef.current?.abort();
      navigationRef.current = null;
    };
  }, [cancelNavigation, scope]);

  const closePanel = () => {
    cancelNavigation();
    onClose();
  };
  const backFromPreview = () => {
    cancelNavigation();
    setPreview(null);
  };
  const backFromRoot = () => {
    cancelNavigation();
    setRoot(null);
    setRootItems([]);
    setRootPath('');
    setRootHasMore(false);
    setRootNextOffset(null);
  };

  const files = useMemo(() => {
    const all = [...(snapshot?.outputs || []), ...(snapshot?.contextFiles || [])];
    const normalizedQuery = query.trim().toLowerCase();
    const filtered = all.filter((file) => {
      return !normalizedQuery
        || file.displayName.toLowerCase().includes(normalizedQuery)
        || file.logicalPath.toLowerCase().includes(normalizedQuery)
        || file.mimeType.toLowerCase().includes(normalizedQuery);
    });
    return filtered.sort((left, right) => fileTimestamp(right) - fileTimestamp(left));
  }, [query, snapshot]);
  const projectReferences = snapshot?.projectReferences ?? [];
  const visibleReferences = projectReferences.filter(({ path }) =>
    path.toLowerCase().includes(query.trim().toLowerCase())
  );
  const folders: FolderRow[] = [
    ...(snapshot?.roots ?? []),
    ...visibleReferences.filter(ref => ref.kind === 'folder').map(({ path, status }) => ({
      id: 'reference:' + path,
      kind: 'project' as const,
      referencePath: path,
      displayName: path.split(/[\\/]/).filter(Boolean).pop() || path,
      status: status ?? 'unreadable',
    })),
  ];
  const outputFiles = useMemo(
    () => files.filter((file) => file.section === 'outputs'),
    [files],
  );
  const contextFiles = useMemo(
    () => files.filter((file) => file.section === 'context'),
    [files],
  );

  const openResource = useCallback(async (resource: SessionContextFile | string) => {
    const request = beginNavigation();
    if (!request) return;
    setPreviewLoading(true);
    try {
      const file = typeof resource === 'string'
        ? await sessionApi.getContextFile(sessionId, resource, request.signal)
        : resource;
      if (!request.isCurrent()) return;
      const node = toWorkspaceNode(file);
      const fileAccess: PreviewFileAccess = {
        previewUrl: (resourceId) => sessionApi.contextFilePreviewUrl(sessionId, resourceId),
        downloadUrl: (resourceId) => sessionApi.contextFileDownloadUrl(sessionId, resourceId),
      };
      const content = file.isTextFile && file.status !== 'missing'
        ? await sessionApi.readContextFile(sessionId, file.resourceID, request.signal)
        : null;
      if (!request.isCurrent()) return;
      setPreview({
        node,
        fileAccess,
        content: content?.content ?? null,
        truncated: content?.truncated ?? false,
        previewLimitBytes: content?.previewLimitBytes ?? null,
        downloadUrl: fileAccess.downloadUrl(file.resourceID),
      });
      setRoot(null);
    } catch (error) {
      if (request.isCurrent()) setActionError(extractErrorMessage(error, 'Request failed'));
    } finally {
      if (request.isCurrent()) {
        navigationRef.current = null;
        setPreviewLoading(false);
      }
    }
  }, [beginNavigation, sessionId]);

  useEffect(() => {
    if (!requestedResourceID) {
      consumedResourceRef.current = null;
      return;
    }
    if (consumedResourceRef.current === requestedResourceID) return;
    consumedResourceRef.current = requestedResourceID;
    const file = snapshot?.sessionID === sessionId
      ? [...snapshot.outputs, ...snapshot.contextFiles].find((item) => item.resourceID === requestedResourceID)
      : undefined;
    onRequestedResourceConsumed?.();
    // Message cards may point outside the loaded history. Resolve metadata directly.
    void openResource(file ?? requestedResourceID);
  }, [onRequestedResourceConsumed, openResource, requestedResourceID, sessionId, snapshot]);

  const openRootFile = useCallback(async (selectedRoot: FolderRow, item: SessionContextRootNode) => {
    const request = beginNavigation();
    if (!request) return;
    const node: WorkspaceNode = {
      name: item.name,
      path: item.path,
      type: 'file',
      size: item.size ?? undefined,
      modified_at: item.modifiedAt ? item.modifiedAt / 1000 : undefined,
      is_text_file: item.isTextFile,
    };
    const referencePath = selectedRoot.referencePath;
    const fileAccess: PreviewFileAccess = referencePath ? {
      previewUrl: path => projectFileUrl(referencePath, path),
      downloadUrl: path => projectFileUrl(referencePath, path),
    } : {
      previewUrl: (path) => sessionApi.contextRootPreviewUrl(sessionId, selectedRoot.id, path),
      downloadUrl: (path) => sessionApi.contextRootDownloadUrl(sessionId, selectedRoot.id, path),
    };
    setActionError(null);
    setPreviewLoading(true);
    try {
      const content = item.isTextFile
        ? await (referencePath ? readProjectFile(referencePath, item.path, request.signal)
          : sessionApi.readContextRootFile(sessionId, selectedRoot.id, item.path, request.signal))
        : null;
      if (!request.isCurrent()) return;
      setPreview({
        node,
        fileAccess,
        content: content?.content ?? null,
        truncated: content?.truncated ?? false,
        previewLimitBytes: content?.previewLimitBytes ?? null,
        downloadUrl: fileAccess.downloadUrl(item.path),
      });
      setFullscreen(false);
    } catch (error) {
      if (request.isCurrent()) setActionError(extractErrorMessage(error, 'Request failed'));
    } finally {
      if (request.isCurrent()) {
        navigationRef.current = null;
        setPreviewLoading(false);
      }
    }
  }, [beginNavigation, sessionId]);

  const loadRoot = useCallback(async (selectedRoot: FolderRow, path = '', offset = 0) => {
    if (offset > 0 && navigationRef.current) return;
    const request = beginNavigation();
    if (!request) return;
    setRootLoading(true);
    setRoot(selectedRoot);
    setRootPath(path);
    setPreview(null);
    if (offset === 0) {
      setRootItems([]);
      setRootHasMore(false);
      setRootNextOffset(null);
    }
    try {
      const response = selectedRoot.referencePath
        ? await listProjectFolder(selectedRoot.referencePath, path, request.signal)
        : await sessionApi.listContextRoot(sessionId, selectedRoot.id, { path, offset }, request.signal);
      if (!request.isCurrent()) return;
      setRootItems((current) => offset === 0 ? response.items : [
        ...current, ...response.items.filter((item) => !current.some((loaded) => loaded.path === item.path)),
      ]);
      setRootHasMore(response.hasMore);
      setRootNextOffset(response.nextOffset);
    } catch (error) {
      if (request.isCurrent()) setActionError(extractErrorMessage(error, 'Request failed'));
    } finally {
      if (request.isCurrent()) {
        navigationRef.current = null;
        setRootLoading(false);
      }
    }
  }, [beginNavigation, sessionId]);

  async function browseFolder() {
    setChoosingFolder(true);
    setActionError(null);
    try {
      const path = await chooseLocalPath('folder');
      if (path && scopeRef.current === scope && scope.active) setFolderPath(path);
    } catch (error) {
      if (scopeRef.current === scope && scope.active) {
        setActionError(extractErrorMessage(error, t('context.folderBrowseFailed')));
      }
    } finally {
      if (scopeRef.current === scope && scope.active) setChoosingFolder(false);
    }
  }

  const addFolder = useCallback(async () => {
    const path = folderPath.trim();
    if (!path) return;
    setActionError(null);
    setFolderBusy(true);
    try {
      await sessionApi.addContextFolder(sessionId, path);
      if (scopeRef.current !== scope || !scope.active) return;
      setFolderPath('');
      setShowFolderInput(false);
      await onRefresh();
    } catch (error) {
      if (scopeRef.current === scope && scope.active) setActionError(extractErrorMessage(error, 'Request failed'));
    } finally {
      if (scopeRef.current === scope && scope.active) setFolderBusy(false);
    }
  }, [folderPath, onRefresh, scope, sessionId]);

  const removeFolder = useCallback(async (selectedRoot: SessionContextRoot) => {
    setActionError(null);
    try {
      await sessionApi.removeContextFolder(sessionId, selectedRoot.id);
      if (scopeRef.current !== scope || !scope.active) return;
      if (root?.id === selectedRoot.id) {
        cancelNavigation();
        setRoot(null);
        setRootItems([]);
        setRootPath('');
        setPreview(null);
      }
      await onRefresh();
    } catch (error) {
      if (scopeRef.current === scope && scope.active) setActionError(extractErrorMessage(error, 'Request failed'));
    }
  }, [cancelNavigation, onRefresh, root?.id, scope, sessionId]);

  const previewPending = previewLoading && (
    <div className="pointer-events-none absolute inset-x-0 bottom-0 top-[52px] z-10 grid place-items-center bg-ui-surface/60"><LoadingSpinner /></div>
  );

  if (preview) {
    return (
      <div className="relative flex h-full min-h-0 flex-col bg-ui-surface">
        <div className="flex h-[52px] flex-shrink-0 items-center gap-2 border-b border-ui-border px-3">
          <button type="button" onClick={backFromPreview} aria-label={t('context.back')} className="rounded p-1.5 text-ui-secondary hover:bg-ui-hover">
            <ArrowLeft className="h-4 w-4" />
          </button>
          <span className="min-w-0 flex-1 truncate text-sm font-medium text-ui-text">{preview.node.name}</span>
          <a href={preview.downloadUrl} download={preview.node.name} className="rounded p-1.5 text-ui-secondary hover:bg-ui-hover" title={t('context.download')}>
            <Download className="h-4 w-4" />
          </a>
          <button type="button" onClick={() => setFullscreen(true)} className="rounded p-1.5 text-ui-secondary hover:bg-ui-hover" title={t('context.fullscreen')}>
            <Maximize2 className="h-4 w-4" />
          </button>
          <button type="button" onClick={closePanel} aria-label={t('context.close')} className="rounded p-1.5 text-ui-secondary hover:bg-ui-hover">
            <X className="h-4 w-4" />
          </button>
        </div>
        {actionError && <div className="border-b border-red-200 bg-red-50 px-3 py-2 text-xs text-red-600">{actionError}</div>}
        <div className="min-h-0 flex-1">
          {/* Loading preview translations must not suspend and reset the Session panel. */}
          <Suspense fallback={<LoadingSpinner className="py-10" />}>
            <FilePreviewRenderer
              node={preview.node}
              content={preview.content}
              editing={false}
              editContent={null}
              truncated={preview.truncated}
              previewLimitBytes={preview.previewLimitBytes}
              fileAccess={preview.fileAccess}
              onEditChange={() => undefined}
            />
          </Suspense>
        </div>
        {previewPending}
        {fullscreen && (
          <Suspense fallback={null}>
            <PreviewModal
              node={preview.node}
              content={preview.content}
              truncated={preview.truncated}
              previewLimitBytes={preview.previewLimitBytes}
              fileAccess={preview.fileAccess}
              onClose={() => setFullscreen(false)}
            />
          </Suspense>
        )}
      </div>
    );
  }

  if (root) {
    const parentPath = rootPath.includes('/') ? rootPath.slice(0, rootPath.lastIndexOf('/')) : '';
    return (
      <div className="relative flex h-full min-h-0 flex-col bg-ui-surface">
        <div className="flex h-[52px] flex-shrink-0 items-center gap-2 border-b border-ui-border px-3">
          <button type="button" onClick={backFromRoot} aria-label={t('context.back')} className="rounded p-1.5 text-ui-secondary hover:bg-ui-hover">
            <ArrowLeft className="h-4 w-4" />
          </button>
          <div className="min-w-0 flex-1">
            <div className="truncate text-sm font-medium text-ui-text">{root.displayName}</div>
            {rootPath && <div className="truncate text-xs leading-4 text-ui-muted">{rootPath}</div>}
          </div>
          <button type="button" onClick={closePanel} aria-label={t('context.close')} className="rounded p-1.5 text-ui-secondary hover:bg-ui-hover"><X className="h-4 w-4" /></button>
        </div>
        {actionError && <div className="border-b border-red-200 bg-red-50 px-3 py-2 text-xs text-red-600">{actionError}</div>}
        <div className="min-h-0 flex-1 overflow-y-auto p-3">
          {rootPath && (
            <button type="button" onClick={() => void loadRoot(root, parentPath)} className="mb-2 flex w-full items-center gap-2 rounded-lg px-2 py-2 text-[13px] leading-5 text-ui-secondary hover:bg-ui-hover">
              <ArrowLeft className="h-3.5 w-3.5" />
              {t('context.parentFolder')}
            </button>
          )}
          {rootLoading && rootItems.length === 0 ? <div className="py-8"><LoadingSpinner /></div> : rootItems.length === 0 && !rootHasMore ? (
            <EmptySection>{t('context.emptyFolder')}</EmptySection>
          ) : (
            <div className="space-y-1">
              {rootItems.map((item) => (
                <button
                  key={item.path}
                  type="button"
                  onClick={() => item.type === 'directory'
                    ? void loadRoot(root, item.path)
                    : void openRootFile(root, item)}
                  className="flex w-full items-center gap-2 rounded-lg px-2 py-2 text-left hover:bg-ui-hover"
                >
                  {item.type === 'directory' ? <Folder className="h-4 w-4 text-amber-500" /> : <FileText className="h-4 w-4 text-ui-secondary" />}
                  <span className="min-w-0 flex-1 truncate text-sm leading-5 text-ui-text">{item.name}</span>
                  {item.type === 'file' && item.size != null && <span className="text-xs leading-4 text-ui-muted">{formatBytes(item.size)}</span>}
                </button>
              ))}
            </div>
          )}
          {rootHasMore && rootNextOffset != null && (
            <button type="button" disabled={rootLoading || previewLoading} onClick={() => void loadRoot(root, rootPath, rootNextOffset)} className="mt-3 w-full rounded-lg border border-ui-control bg-ui-surface px-3 py-2 text-[13px] leading-5 text-ui-secondary disabled:opacity-50">
              {t(rootLoading ? 'context.loadingMore' : 'context.loadMore')}
            </button>
          )}
        </div>
        {previewPending}
      </div>
    );
  }

  return (
    <div className="relative flex h-full min-h-0 flex-col bg-ui-surface">
      <div className="flex h-[52px] flex-shrink-0 items-center gap-2 border-b border-ui-border px-3">
        {previewLoading ? (
          <button type="button" onClick={cancelNavigation} aria-label={t('context.back')} className="rounded p-1.5 text-ui-secondary"><ArrowLeft className="h-4 w-4" /></button>
        ) : <Sparkles className="h-4 w-4 text-ui-secondary" />}
        <span className="min-w-0 flex-1 truncate text-sm font-medium text-ui-text">{t('context.title')}</span>
        <div className="relative w-28 min-w-0 max-w-[34%]">
          <Search className="absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ui-muted" />
          <input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            aria-label={t('context.searchPlaceholder')}
            placeholder={t('context.searchPlaceholder')}
            className="h-7 w-full rounded-lg border border-ui-control bg-ui-surface pl-8 pr-2 text-[13px] leading-5 text-ui-text outline-none placeholder:text-ui-muted focus:ring-2 focus:ring-ui-focus"
          />
        </div>
        <button type="button" onClick={() => void onRefresh()} className="rounded p-1.5 text-ui-secondary hover:bg-ui-hover" title={t('context.refresh')}>
          <RefreshCw className={`h-4 w-4 ${loading ? 'animate-spin' : ''}`} />
        </button>
        <button type="button" onClick={closePanel} aria-label={t('context.close')} className="rounded p-1.5 text-ui-secondary hover:bg-ui-hover"><X className="h-4 w-4" /></button>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto">
        {(actionError || error) && <div className="m-3 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-600">{actionError || error}</div>}
        {snapshot?.hasMore && snapshot?.nextBefore && onLoadMore && (
          <button type="button" disabled={loading} onClick={() => void onLoadMore()} className="mx-3 mt-3 rounded-lg border border-ui-control bg-ui-surface px-3 py-2 text-[13px] leading-5 text-ui-secondary disabled:opacity-50">
            {t(loadingMore ? 'context.loadingMore' : 'context.loadEarlier')}
          </button>
        )}
        {loading && !snapshot ? <div className="py-10"><LoadingSpinner /></div> : (
          <Fragment key={sessionId}>
            <Section title={t('context.progress')} count={snapshot?.progress.length || 0} icon={<SlidersHorizontal className="h-4 w-4" />} defaultOpen={Boolean(snapshot?.progress.length)}>
              {snapshot?.progress.length ? <TodoList items={snapshot.progress} /> : <EmptySection>{t('context.noProgress')}</EmptySection>}
            </Section>

            <Section
              title={t('context.contextFiles')}
              count={projectReferences.length + (snapshot?.contextFiles.length || 0) + (snapshot?.roots.length || 0)}
              icon={<Folder className="h-4 w-4" />}
              actions={(open, expand) => snapshot?.canManageFolders ? (
                <button type="button" onClick={() => { expand(); setShowFolderInput(!open || !showFolderInput); }} className="rounded p-1 text-ui-muted hover:bg-ui-hover hover:text-ui-text" title={t('context.addFolder')}>
                  <FolderPlus className="h-3.5 w-3.5" />
                </button>
              ) : undefined}
            >
              {snapshot?.canManageFolders && showFolderInput && (
                <div className="mb-2 flex gap-1.5">
                  <input disabled={choosingFolder || folderBusy} value={folderPath} onChange={(event) => setFolderPath(event.target.value)} placeholder={t('context.folderPathPlaceholder')} className="h-8 min-w-0 flex-1 rounded-lg border border-ui-control bg-ui-surface px-2 text-[13px] leading-5 text-ui-text outline-none placeholder:text-ui-muted focus:ring-2 focus:ring-ui-focus" />
                  <button type="button" disabled={choosingFolder || folderBusy} onClick={() => void browseFolder()} className="shrink-0 rounded-lg border border-ui-control px-2.5 text-[13px] font-medium text-ui-text hover:bg-ui-hover disabled:opacity-50">
                    {t('nav:history.chooseFolder')}
                  </button>
                  <button type="button" disabled={choosingFolder || folderBusy || !folderPath.trim()} onClick={() => void addFolder()} className="rounded-lg bg-ui-action px-2.5 text-[13px] font-medium text-ui-on-action disabled:opacity-50">
                    {folderBusy ? '…' : t('context.add')}
                  </button>
                </div>
              )}
              <div className="space-y-1">
                {folders.map((item) => (
                  <div key={item.id} className="group flex items-center gap-1 rounded-lg hover:bg-ui-hover">
                    <button type="button" title={item.referencePath} disabled={item.status !== 'available'} onClick={() => void loadRoot(item)} className="flex min-w-0 flex-1 items-center gap-2 px-2 py-1.5 text-left disabled:opacity-50">
                      <Folder className="h-4 w-4 text-amber-500" />
                      <span className="min-w-0 flex-1 truncate text-sm leading-5 text-ui-text">{item.displayName}</span>
                      <span className="text-xs leading-4 text-ui-muted">{t(item.status === 'available' ? 'context.folder' : 'context.folderUnavailable')}</span>
                    </button>
                    {item.kind === 'folder' ? (
                      <button type="button" onClick={() => void removeFolder(item)} className="mr-1 rounded p-1 text-ui-muted opacity-0 hover:bg-ui-hover hover:text-red-500 group-hover:opacity-100 max-md:opacity-100"><X className="h-3 w-3" /></button>
                    ) : <span aria-hidden="true" className="mr-1 w-5 shrink-0" />}
                  </div>
                ))}
                {visibleReferences.filter(ref => ref.kind === 'file').map(({ path }) => (
                  <div key={path} title={path} className="flex items-center gap-2 rounded-lg px-2 py-1.5">
                    <FileText className="h-4 w-4 shrink-0 text-ui-muted" />
                    <span className="min-w-0 flex-1 break-all text-sm leading-5 text-ui-text">{path}</span>
                  </div>
                ))}
                {contextFiles.length > 0 && (
                  <FileRows files={contextFiles} onOpen={openResource} onFocusMessage={onFocusMessage} sessionId={sessionId} />
                )}
                {(snapshot?.roots.length || 0) === 0 && visibleReferences.length === 0 && contextFiles.length === 0 && <EmptySection>{t('context.noContext')}</EmptySection>}
              </div>
            </Section>

            <Section title={t('context.outputs')} count={snapshot?.outputs.length || 0} icon={<Sparkles className="h-4 w-4" />}>
              {outputFiles.length === 0 ? <EmptySection>{t('context.noOutputs')}</EmptySection> : (
                <FileRows files={outputFiles} onOpen={openResource} onFocusMessage={onFocusMessage} sessionId={sessionId} />
              )}
            </Section>

            {(snapshot?.skills.length || 0) > 0 && (
              <Section title={t('context.skills')} count={snapshot?.skills.length || 0} icon={<Sparkles className="h-4 w-4" />} defaultOpen={false}>
                <div className="space-y-1">
                  {snapshot!.skills.map((skill) => <SkillRow key={skill.name} skill={skill} />)}
                </div>
              </Section>
            )}
            <section aria-label={t('context.settings')}>
              <SessionDatasetSection sessionId={sessionId} />
            </section>
          </Fragment>
        )}
        <div ref={cacheUsageContainerRef} data-session-id={sessionId} />
      </div>
      {previewPending}
    </div>
  );
}

function SkillRow({ skill }: { skill: SessionContextSkill }) {
  const { t } = useTranslation('session');
  const failed = skill.status === 'error';
  const error = failed ? skill.error : undefined;
  const label = skill.status === 'loaded' ? t('context.loaded')
    : skill.status === 'loading' ? t('context.loading')
      : failed ? t('context.failed') : t('context.unknown');
  const rowClassName = 'flex items-center gap-2 rounded-lg px-2 py-2 text-sm leading-5 text-ui-text';
  const row = (
    <>
      <Sparkles className="h-3.5 w-3.5 shrink-0 text-ui-secondary" />
      <span className="min-w-0 flex-1 truncate">{skill.name}</span>
      <span className={`shrink-0 text-xs leading-4 ${failed ? 'text-red-600 dark:text-red-400' : 'text-ui-muted'}`}>{label}</span>
    </>
  );
  if (!error) return <div className={rowClassName}>{row}</div>;
  return <SkillError key={error} error={error} rowClassName={rowClassName}>{row}</SkillError>;
}

function SkillError({ error, rowClassName, children }: { error: string; rowClassName: string; children: React.ReactNode }) {
  const [open, setOpen] = useState(false);
  const errorId = useId();
  return (
    <div className="rounded-lg">
      <button
        type="button"
        aria-expanded={open}
        aria-controls={errorId}
        onClick={() => setOpen((value) => !value)}
        className={`${rowClassName} w-full text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ui-focus`}
      >
        {children}
        <ChevronDown aria-hidden="true" className={`h-3 w-3 shrink-0 text-ui-muted ${open ? 'rotate-180' : ''}`} />
      </button>
      <p id={errorId} hidden={!open} className="whitespace-pre-wrap px-2 pb-2 text-xs text-red-600 [overflow-wrap:anywhere] dark:text-red-400">{error}</p>
    </div>
  );
}

function FileRows({
  files,
  onOpen,
  onFocusMessage,
  sessionId,
}: {
  files: SessionContextFile[];
  onOpen: (file: SessionContextFile) => Promise<void>;
  onFocusMessage: (messageId: string) => void;
  sessionId: string;
}) {
  const { t } = useTranslation('session');
  return (
    <div className="space-y-1">
      {files.map((file) => (
        <div key={file.fileKey || file.resourceID} className="group flex items-center gap-1 rounded-lg hover:bg-ui-hover">
          <button type="button" disabled={file.status === 'missing'} onClick={() => void onOpen(file)} className="flex min-w-0 flex-1 items-center gap-2 px-2 py-1.5 text-left disabled:opacity-50">
            <FileText className="h-4 w-4 text-ui-secondary" />
            <span className="min-w-0 flex-1">
              <span className="block truncate text-sm font-medium leading-5 text-ui-text">{file.displayName}</span>
              <span className="block truncate text-xs leading-4 text-ui-muted">{file.logicalPath}</span>
            </span>
            {file.size != null && <span className="text-xs leading-4 text-ui-muted">{formatBytes(file.size)}</span>}
          </button>
          <button type="button" onClick={() => onFocusMessage(file.sourceMessageID)} className="rounded p-1 text-ui-muted opacity-0 hover:bg-ui-hover hover:text-ui-text group-hover:opacity-100 max-md:opacity-100" title={t('context.locateMessage')}>
            <ArrowLeft className="h-3 w-3" />
          </button>
          <a href={sessionApi.contextFileDownloadUrl(sessionId, file.resourceID)} download={file.displayName} className="mr-1 rounded p-1 text-ui-muted opacity-0 hover:bg-ui-hover hover:text-ui-text group-hover:opacity-100 max-md:opacity-100" title={t('context.download')}>
            <Download className="h-3 w-3" />
          </a>
        </div>
      ))}
    </div>
  );
}
