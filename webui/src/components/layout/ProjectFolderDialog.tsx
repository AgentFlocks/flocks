import { createPortal } from 'react-dom';
import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import client from '@/api/client';
import { extractErrorMessage } from '@/utils/error';
import ProjectCreateDialog from './ProjectCreateDialog';
export interface ProjectFolderSummary {
  id: string;
  name?: string | null;
  worktree: string;
  description?: string;
  references?: { kind: 'file' | 'folder'; path: string }[];
}

export function pathBasename(path: string): string {
  const parts = path.replace(/[\\/]+$/, '').split(/[\\/]/);
  return parts[parts.length - 1] || path;
}

export { joinFolderPath } from './ProjectCreateDialog';

interface ProjectFolderDialogProps {
  mode: 'create' | 'rename';
  /** The folder being renamed. */
  project?: ProjectFolderSummary | null;
  onClose: () => void;
  onSaved: (project: ProjectFolderSummary) => void;
}

export default function ProjectFolderDialog(props: ProjectFolderDialogProps) {
  const { t } = useTranslation('nav');
  const [loaded, setLoaded] = useState<ProjectFolderSummary>();
  const [error, setError] = useState<string | null>(null);
  const id = props.mode === 'rename' ? props.project?.id : undefined;
  useEffect(() => {
    if (!id) return;
    const controller = new AbortController();
    setError(null);
    client.get('/api/project/' + encodeURIComponent(id), { signal: controller.signal })
      .then(({ data }) => { if (!controller.signal.aborted) setLoaded(data); })
      .catch(err => { if (!controller.signal.aborted) setError(extractErrorMessage(err, '')); });
    return () => controller.abort();
  }, [id]);
  if (props.mode === 'create') return <ProjectCreateDialog onClose={props.onClose} onSaved={props.onSaved} />;
  if (!loaded || loaded.id !== id) return createPortal(
    <div className="fixed inset-0 z-[70] grid place-items-center bg-zinc-950/40">
      <section role="dialog" aria-label={t('history.renameFolder')} className="rounded-xl bg-ui-surface p-5 text-ui-text">
        <p role="status">{error === null ? t('common:status.loading') : error || t('history.folderRenameFailed')}</p>
        <button type="button" onClick={props.onClose}>{t('history.cancel')}</button>
      </section>
    </div>, document.body);
  return <ProjectCreateDialog key={loaded.id} project={loaded} onClose={props.onClose} onSaved={props.onSaved} />;
}
