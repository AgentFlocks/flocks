import ProjectFolderEntry from './ProjectFolderEntry';
import { chooseLocalPath } from '@/api/projectPathPicker';
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Plus, X } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { extractErrorMessage } from '@/utils/error';
import api from '@/api/client';
import type { ProjectFolderSummary } from './ProjectFolderDialog';

/** Append `name` to a server path with the separator that path uses, so a Windows root does not read `C:\Users\me/name`. */
export function joinFolderPath(root: string, name: string): string {
  const separator = /^(?:[A-Za-z]:|\\\\)/.test(root) ? '\\' : '/';
  return `${root.replace(/[\\/]+$/, '')}${separator}${name}`;
}

type Selection = { kind: 'folder' | 'file'; path: string; id: string };
type Target = { kind: 'output' | 'folder' | 'file' | 'draft'; id?: string };
const absolute = (path: string) => /^(?:\/|[a-z]:[\\/]|\\\\[^\\]+\\[^\\]+)/i.test(path);
type Props = { project?: ProjectFolderSummary | null; onClose: () => void; onSaved: (project: ProjectFolderSummary) => void };

function PathField({
  label,
  value,
  onChange,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
}) {
  const ref = useRef<HTMLTextAreaElement>(null);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    let width = el.clientWidth;
    function fit() {
      if (!el) return;
      const style = getComputedStyle(el);
      const chrome = parseFloat(style.borderTopWidth) + parseFloat(style.borderBottomWidth);
      const padding = parseFloat(style.paddingTop) + parseFloat(style.paddingBottom);
      const limit = 3 * parseFloat(style.lineHeight) + padding + chrome;
      const scroll = el.scrollTop;
      el.style.height = '0px';
      el.style.height = Math.min(el.scrollHeight + chrome, limit) + 'px';
      el.scrollTop = document.activeElement === el ? scroll : el.scrollHeight;
    }
    fit();
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(() => {
      if (width !== el.clientWidth) {
        width = el.clientWidth;
        fit();
      }
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, [value]);
  return (
    <textarea
      ref={ref}
      rows={1}
      aria-label={label}
      value={value}
      title={value}
      spellCheck={false}
      wrap="soft"
      style={{
        resize: 'none',
        overflowWrap: 'anywhere',
        overflowX: 'hidden',
        lineHeight: '16px',
        boxSizing: 'border-box',
      }}
      onBlur={(e) => {
        e.currentTarget.scrollTop = e.currentTarget.scrollHeight;
      }}
      onKeyDown={(e) => {
        if (e.key === 'Enter') e.preventDefault();
      }}
      onChange={(e) => onChange(e.target.value.replace(/[\r\n]/g, ''))}
      className="min-w-0 flex-1 rounded-lg border px-3 py-2 font-mono text-xs"
    />
  );
}

type Entry = { name: string; path: string; type?: string };
type DirectoryView = { path: string; parent: string | null; entries: Entry[]; roots?: Entry[] };

function PathDialog({
  file,
  workspace,
  initialPath,
  onSelect,
  onClose,
}: {
  file: boolean;
  workspace: string;
  initialPath: string;
  onSelect: (path: string) => void;
  onClose: () => void;
}) {
  const { t } = useTranslation('nav');
  const [path, setPath] = useState(initialPath);
  const [view, setView] = useState<DirectoryView | null>(null);
  const [error, setError] = useState('');
  const separator = workspace.includes('\\') ? '\\' : '/';
  useEffect(() => {
    let live = true;
    setView(null);
    setError('');
    async function load() {
      if (!file) {
        return (
          await api.get<DirectoryView>('/api/project/folders', {
            params: { path: path || undefined, nearest: true },
          })
        ).data;
      }
      if (!workspace) throw new Error(t('history.workspaceError'));
      const { data } = await api.get<Entry[]>('/api/workspace/list', { params: { path } });
      return {
        path: workspace + (path ? separator + path : ''),
        parent: path ? path.split(/[\\/]/).slice(0, -1).join(separator) : null,
        entries: data,
      };
    }
    load()
      .then((result) => {
        if (live) setView(result);
      })
      .catch(() => {
        if (live) setError(t('history.readDirectoryError'));
      });
    return () => {
      live = false;
    };
  }, [file, path, workspace, separator]);
  const button = 'rounded-lg border px-3 py-1.5 text-sm';
  const title = file ? t('history.pickFile') : t('history.pickFolder');
  return createPortal(
    <div
      className="fixed inset-0 z-[80] flex items-center justify-center bg-zinc-950/40 p-4"
      onKeyDown={(e) => {
        if (e.key === 'Escape') {
          e.stopPropagation();
          onClose();
        }
      }}
    >
      <section
        role="dialog"
        aria-modal="true"
        aria-label={title}
        className="w-full max-w-lg space-y-3 rounded-2xl bg-white p-5 shadow-xl dark:bg-zinc-900"
      >
        <div className="flex items-center justify-between">
          <h2 className="font-semibold">{title}</h2>
          <button autoFocus type="button" aria-label={t('history.closePicker')} onClick={onClose}>
            <X size={16} />
          </button>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            className={button + ' shrink-0'}
            disabled={view?.parent == null}
            onClick={() => setPath(view!.parent!)}
          >
            {t('history.upOne')}
          </button>
          <span className="min-w-0 break-all font-mono text-xs">{view?.path}</span>
        </div>
        <div className="h-56 overflow-y-auto rounded-lg border p-1">
          {view ? (
            <>
              {view.entries.map((entry) => (
                <button
                  type="button"
                  key={entry.path}
                  className="block w-full rounded px-2 py-1.5 text-left text-sm hover:bg-ui-hover"
                  onClick={() =>
                    file && entry.type === 'file'
                      ? onSelect(workspace + separator + entry.path)
                      : setPath(entry.path)
                  }
                >
                  {entry.name}
                  {entry.type === 'file' ? '' : '/'}
                </button>
              ))}
              {!view.entries.length && (
                <p className="p-2 text-xs text-ui-muted">
                  {file ? t('history.emptyDirectory') : t('history.noSubfolders')}
                </p>
              )}
            </>
          ) : (
            <p className="p-2 text-sm">{error || t('history.loadingDirectory')}</p>
          )}
        </div>
        <div className="flex justify-end gap-2">
          <button type="button" className={button} onClick={onClose}>
            {t('history.cancel')}
          </button>
          {!file && (
            <button
              type="button"
              disabled={!view}
              className={button + ' bg-red-600 text-white'}
              onClick={() => view && onSelect(view.path)}
            >
              {t('history.useFolder')}
            </button>
          )}
        </div>
      </section>
    </div>,
    document.body,
  );
}

export default function ProjectCreateDialog({ project, onClose, onSaved }: Props) {
  const { t } = useTranslation('nav');
  const [folderDraft, setFolderDraft] = useState<string | null>(null);
  const [name, setName] = useState(project?.name ?? '');
  const [description, setDescription] = useState(project?.description ?? '');
  const [items, setItems] = useState<Selection[]>(() => (project?.references ?? []).map((ref, i) => ({ ...ref, id: 'ref-' + i })));
  const [output, setOutput] = useState<string | null>();
  const [root, setRoot] = useState('');
  const [projectParent, setProjectParent] = useState('');
  useEffect(() => {
    let active = true;
    api
      .get('/api/project/workspace-root')
      .then(({ data }) => {
        if (active && data.path && absolute(data.path)) {
          setRoot(data.path);
          setProjectParent(data.projectParent ?? '');
        }
      })
      .catch(() => {
        if (active) setError(t('history.workspaceError'));
      });
    return () => {
      active = false;
    };
  }, []);
  const [picker, setPicker] = useState<Target | null>(null);
  const serial = useRef(0);
  const [busy, setBusy] = useState(false);
  const [choosing, setChoosing] = useState(false);
  const [error, setError] = useState('');

  const title = name.trim();
  const defaultPath = projectParent
    ? joinFolderPath(projectParent, title || t('history.projectName'))
    : '';
  useEffect(() => {
    const close = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !busy && !choosing && !picker) onClose();
    };
    document.addEventListener('keydown', close);
    return () => document.removeEventListener('keydown', close);
  }, [busy, choosing, onClose, picker]);

  function updatePath(next: Target, path: string) {
    if (next.kind === 'draft') {
      setFolderDraft(path);
      return;
    }
    if (next.kind === 'output') {
      setOutput(path);
      return;
    }
    const kind = next.kind;
    const id = next.id || String(++serial.current);
    setItems((old) =>
      next.id ? old.map((prev) => (prev.id === id ? { ...prev, path } : prev)) : [...old, { id, kind, path }],
    );
  }
  async function browse(next: Target) {
    setChoosing(true);
    setError('');
    try {
      const path = await chooseLocalPath(next.kind === 'file' ? 'file' : 'folder');
      if (path) updatePath(next, path);
    } catch {
      setPicker(next);
    } finally {
      setChoosing(false);
    }
  }

  async function create() {
    if (busy || !title) return;
    if (!project && (/[/\\<>:"|?*\u0000-\u001f]/.test(title) || /[. ]$/.test(title) || title === '.')) {
      setError(t('history.invalidProjectName'));
      return;
    }
    if (items.some((i) => !absolute(i.path)) || (output && !absolute(output))) {
      setError(t('history.absolutePaths'));
      return;
    }
    setBusy(true);
    setError('');
    try {
      const settings = {
        name: title,
        description: description.trim(),
        references: items.map(({ kind, path }) => ({ kind, path })),
      };
      const worktree = (output ?? defaultPath).trim();
      if (!project && !worktree) throw new Error(t('history.folderPathEmpty'));
      const { data } = project
        ? await api.patch('/api/project/' + encodeURIComponent(project.id), settings)
        : await api.post('/api/project', { ...settings, worktree });
      onSaved(data);
    } catch (e: unknown) {
      setError(extractErrorMessage(e, t('history.folderCreateFailed')));
    } finally {
      setBusy(false);
    }
  }

  const field =
    'w-full rounded-lg border border-zinc-200 bg-white px-3 py-2 text-sm focus:border-red-500 outline-none dark:border-zinc-700 dark:bg-zinc-950';
  const button =
    'inline-flex items-center gap-1.5 rounded-lg border border-zinc-200 px-3 py-1.5 text-sm hover:bg-zinc-50 dark:border-zinc-700 dark:hover:bg-zinc-800';
  function pathRow(
    label: string,
    path: string,
    onBrowse: () => void,
    onRemove: () => void,
    onEdit: (value: string) => void,
    key: string,
  ) {
    return (
      <div key={key} className="flex items-center gap-2 text-sm">
        <span className="w-16 shrink-0 whitespace-nowrap">{label}：</span>
        <PathField
          label={label === t('history.folderLabel') ? t('history.folderPath') : t('history.filePath')}
          value={path}
          onChange={onEdit}
        />
        <button type="button" className={button + ' shrink-0'} onClick={onBrowse}>
          {t('history.chooseFolder')}
        </button>
        <button type="button" aria-label={t('history.removePath', { path })} onClick={onRemove}>
          <X size={15} />
        </button>
      </div>
    );
  }
  return createPortal(
    <div className="fixed inset-0 z-[70] flex items-center justify-center bg-zinc-950/40 p-4">
      <form
        role="dialog"
        aria-modal="true"
        aria-labelledby="rex-project-title"
        className="max-h-[90vh] w-full max-w-lg space-y-4 overflow-auto rounded-2xl bg-white p-5 text-ui-text shadow-xl dark:bg-zinc-900"
        onSubmit={(e) => {
          e.preventDefault();
          void create();
        }}
      >
        <div className="flex items-center justify-between">
          <h2 id="rex-project-title" className="font-semibold">
            {t(project ? 'history.renameFolder' : 'history.newFolder')}
          </h2>
          <button
            type="button"
            disabled={busy || choosing}
            aria-label={t('history.cancel')}
            onClick={onClose}
          >
            <X size={18} />
          </button>
        </div>
        <fieldset disabled={busy || choosing} className="space-y-4">
          <label className="flex items-center gap-2 text-sm">
            <span className="w-16 shrink-0 whitespace-nowrap">{t('history.projectName')}</span>
            <input
              required
              autoFocus
              maxLength={80}
              className={field + ' min-w-0 flex-1'}
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder={t('history.projectNameHint')}
            />
          </label>
          <label className="flex items-start gap-2 text-sm">
            <span className="w-16 shrink-0 whitespace-nowrap pt-2">{t('history.projectIntro')}</span>
            <textarea
              rows={3}
              className={field + ' min-w-0 flex-1'}
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder={t('history.introHint')}
            />
          </label>
          <section aria-labelledby="rex-project-context" className="space-y-2">
            <h3 id="rex-project-context" className="text-sm font-medium">
              {t('history.context')}
            </h3>
            {project && <div className="flex items-center gap-2 text-sm">
              <span className="w-16 shrink-0">{t('workspace')}</span>
              <span className="min-w-0 break-all text-ui-secondary">{project.worktree}</span>
            </div>}
            {!project && output !== null &&
              pathRow(
                t('history.folderLabel'),
                output ?? defaultPath,
                () => void browse({ kind: 'output' }),
                () => setOutput(null),
                setOutput,
                'output',
              )}
            <div className="space-y-2">
              {items.map((item) =>
                pathRow(
                  item.kind === 'folder' ? t('history.folderLabel') : t('history.fileLabel'),
                  item.path,
                  () => void browse({ kind: item.kind, id: item.id }),
                  () => setItems((old) => old.filter((prev) => prev.id !== item.id)),
                  (value) => updatePath({ kind: item.kind, id: item.id }, value),
                  item.id,
                ),
              )}
              <div className="flex flex-col items-start gap-2">
                <ProjectFolderEntry draft={folderDraft} onChange={setFolderDraft} buttonClass={button}
                  onBrowse={() => void browse({ kind: 'draft' })}
                  onAdd={path => {
                    if (!absolute(path)) {
                      setError(t('history.absolutePaths'));
                      return;
                    }
                    updatePath({ kind: 'folder' }, path);
                    setFolderDraft(null);
                    setError('');
                  }} />
                <button type="button" className={button} onClick={() => void browse({ kind: 'file' })}>
                  <Plus size={15} />
                  {t('history.addFile')}
                </button>
              </div>
            </div>
          </section>
        </fieldset>
        {picker && (
          <PathDialog
            file={picker.kind === 'file'}
            workspace={root}
            initialPath={
              picker.kind === 'output'
                ? (output ?? defaultPath)
                : picker.kind === 'folder'
                  ? items.find((item) => item.id === picker.id)?.path || ''
                  : ''
            }
            onClose={() => setPicker(null)}
            onSelect={(path) => {
              updatePath(picker, path);
              setPicker(null);
            }}
          />
        )}
        {error && (
          <p role="alert" className="text-sm text-red-600">
            {error}
          </p>
        )}
        <div className="flex justify-end gap-2">
          <button type="button" disabled={busy || choosing} className={button} onClick={onClose}>
            {t('history.cancel')}
          </button>
          <button
            disabled={busy || choosing || !title}
            className="rounded-lg bg-red-600 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50"
          >
            {project ? t('history.saveName') : busy ? t('history.creatingProject') : t('history.createFolder')}
          </button>
        </div>
      </form>
    </div>,
    document.body,
  );
}
