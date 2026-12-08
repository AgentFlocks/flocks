import { useEffect, useRef, useState } from 'react';
import { ChevronDown, FolderUp, Paperclip } from 'lucide-react';
import { useTranslation } from 'react-i18next';

interface ComposerAttachmentMenuProps {
  onSelectFiles: () => void;
  onSelectFolder: () => void;
}

const itemClassName = 'group flex h-10 w-full items-center gap-2.5 rounded-[9px] px-2 text-left text-[13px] font-medium text-zinc-700 transition-colors hover:bg-zinc-100/90 hover:text-zinc-950 focus-visible:outline focus-visible:outline-2 focus-visible:outline-sky-500 dark:text-zinc-200 dark:hover:bg-white/[0.07] dark:hover:text-white';
const iconClassName = 'grid h-7 w-7 shrink-0 place-items-center text-zinc-500 transition-colors group-hover:text-zinc-800 dark:text-zinc-400 dark:group-hover:text-white';

/** Keep one attachment entry while retaining both native picker modes. */
export default function ComposerAttachmentMenu({ onSelectFiles, onSelectFolder }: ComposerAttachmentMenuProps) {
  const { t } = useTranslation('session');
  const [expanded, setExpanded] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const filesButtonRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (expanded) filesButtonRef.current?.focus();
  }, [expanded]);

  return (
    <div
      onKeyDown={(event) => {
        if (expanded && (event.key === 'Escape' || event.key === 'ArrowLeft')) {
          event.preventDefault();
          event.stopPropagation();
          setExpanded(false);
          triggerRef.current?.focus();
        }
      }}
    >
      <button
        ref={triggerRef}
        type="button"
        role="menuitem"
        aria-haspopup="menu"
        aria-expanded={expanded}
        onClick={() => setExpanded((open) => !open)}
        className={itemClassName}
      >
        <span className={iconClassName}>
          <Paperclip aria-hidden="true" className="h-3.5 w-3.5" />
        </span>
        <span className="min-w-0 flex-1 truncate">{t('chat.addMenu.files')}</span>
        <ChevronDown aria-hidden="true" className={`h-3.5 w-3.5 shrink-0 transition-transform ${expanded ? 'rotate-180' : ''}`} />
      </button>
      {expanded && (
        <div role="menu" aria-label={t('chat.addMenu.files')} className="ml-5 border-l border-zinc-200 pl-1 dark:border-zinc-700">
          <button ref={filesButtonRef} type="button" role="menuitem" onClick={onSelectFiles} className={itemClassName}>
            <span className={iconClassName}>
              <Paperclip aria-hidden="true" className="h-3.5 w-3.5" />
            </span>
            <span>{t('chat.addMenu.selectFiles')}</span>
          </button>
          <button type="button" role="menuitem" onClick={onSelectFolder} className={itemClassName}>
            <span className={iconClassName}>
              <FolderUp aria-hidden="true" className="h-3.5 w-3.5" />
            </span>
            <span>{t('chat.addMenu.selectFolder')}</span>
          </button>
        </div>
      )}
    </div>
  );
}
