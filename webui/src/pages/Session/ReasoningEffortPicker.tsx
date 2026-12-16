import { useEffect, useRef, useState } from 'react';
import { Brain, ChevronDown, RotateCw } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import type { ReasoningEffortReadStatus } from '@/hooks/useModelReasoningEffort';
import type { ReasoningEffortOptions } from '@/types';
import {
  isReasoningEffortLevel,
  reasoningEffortLock,
  sendableReasoningEffort,
  type ReasoningEffortChoice,
} from '@/utils/sessionReasoningEffort';
import SessionComposerMenu, { SessionComposerMenuHeader, SessionModeOption } from './SessionComposerMenu';

interface ReasoningEffortPickerProps {
  /** What the current model offers; null hides the picker (no levels, loading), unless the read failed. */
  options: ReasoningEffortOptions | null;
  /** Where the read of `options` stands; a failed read shows a chip that reads them again. */
  status?: ReasoningEffortReadStatus;
  /** The session's choice; null follows the model's own setting. */
  choice: ReasoningEffortChoice;
  onChoose: (choice: ReasoningEffortChoice) => void;
  /** Called when the menu opens, or a failed read is retried, to read the model's options again. */
  onOpen?: () => void;
}

/** The composer's reasoning-effort chip: shows the level the next message uses and lets the user pick one. */
export default function ReasoningEffortPicker({ options, status, choice, onChoose, onOpen }: ReasoningEffortPickerProps) {
  const { t } = useTranslation('session');
  const anchorRef = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const lock = reasoningEffortLock(options);
  const menuOpen = open && Boolean(options) && !lock;

  useEffect(() => {
    if (!menuOpen) return;
    const onMouseDown = (event: MouseEvent) => {
      const target = event.target as HTMLElement | null;
      if (!target?.closest('[data-reasoning-effort-selector]')) setOpen(false);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false);
    };
    document.addEventListener('mousedown', onMouseDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onMouseDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [menuOpen]);

  if (!options) {
    if (status !== 'failed') return null;
    // Not hidden: the session's level is not applied while the model's levels cannot be read.
    const failedTitle = t('reasoningPicker.failedTitle');
    return (
      <div className="relative shrink-0" data-reasoning-effort-selector>
        <button
          type="button"
          onClick={() => onOpen?.()}
          aria-label={failedTitle}
          title={failedTitle}
          className="flex h-7 items-center gap-1.5 rounded-lg px-2 text-xs text-amber-600 transition-colors hover:bg-zinc-200/60 dark:text-amber-400 dark:hover:bg-zinc-800"
        >
          <Brain className="h-3 w-3 shrink-0" />
          <span className="whitespace-nowrap font-medium">
            {t('reasoningPicker.chip', { level: t('reasoningPicker.failed') })}
          </span>
          <RotateCw className="h-3 w-3 shrink-0" />
        </button>
      </div>
    );
  }

  const levelLabel = (level: string | null | undefined) => {
    const normalized = level?.trim().toLowerCase();
    if (isReasoningEffortLevel(normalized)) return t(`reasoningPicker.levels.${normalized}`);
    return level?.trim() ?? '';
  };
  const sent = sendableReasoningEffort(choice, options);
  const pinnedValue = options.extra_body_effort?.trim() ? options.extra_body_effort : null;

  let chipLevel: string;
  let title: string;
  if (lock === 'pinned') {
    chipLevel = pinnedValue ? levelLabel(pinnedValue) : t('reasoningPicker.pinned');
    title = pinnedValue
      ? t('reasoningPicker.pinnedTitle', { level: levelLabel(pinnedValue) })
      : t('reasoningPicker.pinnedEmptyTitle');
  } else if (lock === 'off') {
    chipLevel = t('reasoningPicker.off');
    title = t('reasoningPicker.offTitle');
  } else if (sent) {
    chipLevel = levelLabel(sent);
    title = t('reasoningPicker.chipTitle', { level: chipLevel });
  } else {
    chipLevel = levelLabel(options.effective);
    title = t('reasoningPicker.chipTitleFollow', { level: chipLevel });
  }

  const choose = (next: ReasoningEffortChoice) => {
    onChoose(next);
    setOpen(false);
  };

  return (
    <div ref={anchorRef} className="relative shrink-0" data-reasoning-effort-selector>
      <button
        type="button"
        onClick={() => {
          if (lock) return;
          if (!open) onOpen?.();
          setOpen(!open);
        }}
        aria-disabled={lock ? true : undefined}
        aria-haspopup={lock ? undefined : 'menu'}
        aria-expanded={lock ? undefined : menuOpen}
        aria-label={title}
        title={title}
        className={`flex h-7 items-center gap-1.5 rounded-lg px-2 text-xs transition-colors ${
          lock
            ? 'cursor-not-allowed text-zinc-400 dark:text-zinc-500'
            : 'text-zinc-600 hover:bg-zinc-200/60 hover:text-zinc-900 dark:text-zinc-400 dark:hover:bg-zinc-800 dark:hover:text-zinc-100'
        }`}
      >
        <Brain className="h-3 w-3 shrink-0" />
        <span className="whitespace-nowrap font-medium">
          {t('reasoningPicker.chip', { level: chipLevel })}
        </span>
        {!lock && (
          <ChevronDown className={`h-3 w-3 shrink-0 transition-transform ${menuOpen ? 'rotate-180' : ''}`} />
        )}
      </button>
      {menuOpen && (
        <SessionComposerMenu
          anchorRef={anchorRef}
          data-reasoning-effort-selector
          role="menu"
          aria-label={t('reasoningPicker.title')}
          header={(
            <SessionComposerMenuHeader
              title={t('reasoningPicker.title')}
              hint={options.reasoning_off ? t('reasoningPicker.offStillApplies') : t('reasoningPicker.hint')}
            />
          )}
          contentClassName="space-y-0.5 p-1.5"
        >
          <SessionModeOption
            role="menuitemradio"
            aria-checked={!sent}
            selected={!sent}
            label={t('reasoningPicker.follow')}
            description={t('reasoningPicker.followDescription', { level: levelLabel(options.effective) })}
            onClick={() => choose(null)}
          />
          {options.levels.filter(isReasoningEffortLevel).map((level) => (
            <SessionModeOption
              key={level}
              role="menuitemradio"
              aria-checked={sent === level}
              selected={sent === level}
              label={levelLabel(level)}
              description={t(`reasoningPicker.descriptions.${level}`)}
              onClick={() => choose(level)}
            />
          ))}
        </SessionComposerMenu>
      )}
    </div>
  );
}
