import { useEffect, useId, useRef, useState } from 'react';
import { AlertTriangle } from 'lucide-react';
import { useTranslation } from 'react-i18next';

export type UninstallMode = 'uninstall' | 'delete';

/**
 * 卸载 of a custom scene its extension can delete: the same confirmation as
 * any uninstall, with the choice between 仅卸载 (the scene stays in the scene
 * manager, ready to install again) and 卸载并删除 (it leaves the scene manager
 * for good). 仅卸载 is preselected; the confirm button says what it will do.
 * Looks and behaves like the product's confirmation dialog (ConfirmDialog).
 */
export default function UninstallDialog({ description, onCancel, onConfirm }: {
  description: string;
  onCancel: () => void;
  onConfirm: (mode: UninstallMode) => void;
}) {
  const { t } = useTranslation('sceneSuites');
  const { t: tCommon } = useTranslation('common');
  const [mode, setMode] = useState<UninstallMode>('uninstall');
  const dialogRef = useRef<HTMLDialogElement>(null);
  const confirmRef = useRef<HTMLButtonElement>(null);
  const titleId = useId();
  const descriptionId = useId();
  const radioName = useId();
  const cancelRef = useRef(onCancel);
  cancelRef.current = onCancel;

  useEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const dialog = dialogRef.current;
    if (dialog && !dialog.open) {
      if (typeof dialog.showModal === 'function') dialog.showModal();
      else dialog.setAttribute('open', '');
    }
    confirmRef.current?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        cancelRef.current();
      }
    };
    document.addEventListener('keydown', onKeyDown, true);
    return () => {
      document.removeEventListener('keydown', onKeyDown, true);
      if (previous?.isConnected) previous.focus({ preventScroll: true });
    };
  }, []);

  const option = (value: UninstallMode, label: string, hint: string) => (
    <label
      className={`flex cursor-pointer items-start gap-2.5 rounded-lg border px-3 py-2.5 transition-colors ${
        mode === value
          ? 'border-red-300 bg-red-50/60 dark:border-red-500/40 dark:bg-red-500/10'
          : 'border-gray-200 hover:bg-gray-50 dark:border-zinc-700 dark:hover:bg-zinc-800'
      }`}
    >
      <input
        type="radio"
        name={radioName}
        value={value}
        checked={mode === value}
        onChange={() => setMode(value)}
        className="mt-0.5 h-4 w-4 shrink-0 accent-red-600"
      />
      <span className="min-w-0">
        <span className="block text-sm font-medium text-gray-900 dark:text-zinc-100">{label}</span>
        <span className="mt-0.5 block text-xs leading-5 text-gray-500 dark:text-zinc-400">{hint}</span>
      </span>
    </label>
  );

  return (
    <dialog
      ref={dialogRef}
      role="alertdialog"
      aria-modal="true"
      aria-labelledby={titleId}
      aria-describedby={descriptionId}
      data-testid="scene-uninstall-dialog"
      className="m-auto w-[calc(100%-2rem)] max-w-md overflow-visible bg-transparent p-0 backdrop:bg-black/40"
      onCancel={(event) => {
        event.preventDefault();
        onCancel();
      }}
      onMouseDown={(event) => {
        // Only the backdrop reaches the <dialog> itself; the panel below covers the box.
        if (event.target === event.currentTarget) onCancel();
      }}
    >
      <div className="flex max-h-[calc(100vh-2rem)] w-full flex-col overflow-hidden rounded-xl border border-zinc-200 bg-white p-6 shadow-xl dark:border-zinc-700 dark:bg-zinc-900">
        <div className="flex items-start gap-3">
          <div className="flex-shrink-0 rounded-lg bg-red-100 p-2 dark:bg-red-500/15">
            <AlertTriangle className="h-5 w-5 text-red-600 dark:text-red-300" />
          </div>
          <div className="min-w-0 flex-1">
            <h3 id={titleId} className="mb-1 font-semibold text-gray-900 dark:text-zinc-100">{t('confirm.uninstallTitle')}</h3>
            <p id={descriptionId} className="max-h-[30vh] overflow-auto whitespace-pre-wrap break-words text-sm leading-6 text-gray-600 dark:text-zinc-300">
              {description}
            </p>
          </div>
        </div>
        <fieldset className="mt-4 space-y-2">
          <legend className="mb-1.5 text-xs font-medium text-gray-500 dark:text-zinc-400">{t('confirm.uninstallMode')}</legend>
          {option('uninstall', t('confirm.uninstallOnly'), t('confirm.uninstallOnlyHint'))}
          {option('delete', t('confirm.uninstallAndDelete'), t('confirm.uninstallAndDeleteHint'))}
        </fieldset>
        <div className="mt-5 flex justify-end gap-3">
          <button
            type="button"
            onClick={onCancel}
            className="rounded-lg bg-gray-100 px-4 py-2 text-sm text-gray-700 transition-colors hover:bg-gray-200 dark:bg-zinc-800 dark:text-zinc-200 dark:hover:bg-zinc-700"
          >
            {tCommon('button.cancel')}
          </button>
          <button
            ref={confirmRef}
            type="button"
            onClick={() => onConfirm(mode)}
            className="rounded-lg bg-red-600 px-4 py-2 text-sm text-white transition-colors hover:bg-red-700"
          >
            {mode === 'delete' ? t('confirm.uninstallAndDeleteConfirm') : t('confirm.uninstallConfirm')}
          </button>
        </div>
      </div>
    </dialog>
  );
}
