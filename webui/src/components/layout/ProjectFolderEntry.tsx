import { FolderPlus } from 'lucide-react';
import { useTranslation } from 'react-i18next';

interface Props {
  draft: string | null;
  onChange: (value: string) => void;
  onBrowse: () => void;
  onAdd: (path: string) => void;
  buttonClass: string;
}

export default function ProjectFolderEntry({ draft, onChange, onBrowse, onAdd, buttonClass }: Props) {
  const { t } = useTranslation('nav');
  if (draft === null) {
    return <button type="button" className={buttonClass} onClick={() => onChange('')}>
      <FolderPlus size={15} />{t('history.addFolder')}
    </button>;
  }
  return (
    <div className="flex w-full items-center gap-2">
      <input autoFocus value={draft} aria-label={t('session:context.folderPathPlaceholder')}
        placeholder={t('session:context.folderPathPlaceholder')}
        className="min-w-0 flex-1 rounded-lg border border-ui-control bg-ui-surface px-3 py-1.5 text-sm text-ui-text"
        onChange={event => onChange(event.target.value)}
        onKeyDown={event => {
          if (event.key === 'Enter' && !event.nativeEvent.isComposing) {
            event.preventDefault();
            if (draft.trim()) onAdd(draft.trim());
          }
        }} />
      <button type="button" className={buttonClass} onClick={onBrowse}>{t('history.chooseFolder')}</button>
      <button type="button" className="rounded-lg bg-red-600 px-3 py-1.5 text-sm font-medium text-white disabled:opacity-50"
        disabled={!draft.trim()} onClick={() => onAdd(draft.trim())}>{t('session:context.add')}</button>
    </div>
  );
}
