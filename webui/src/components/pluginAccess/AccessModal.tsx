import { useEffect, useId, type ReactNode } from 'react';
import { X } from 'lucide-react';
import { BTN, BTN_PRIMARY, ICON_BTN, INPUT } from './styles';

/**
 * The shell of the plugin-rules dialogs, as the v0.5 prototype's .modal-panel:
 * a 560px panel over a dimmed page, its body scrolling between a fixed title
 * and a fixed footer (so Save stays in view on a phone).
 */
export default function AccessModal({
  title,
  subtitle,
  closeLabel,
  onClose,
  children,
  footer,
  width = 'max-w-[560px]',
  testId,
}: {
  title: string;
  subtitle?: ReactNode;
  closeLabel: string;
  onClose: () => void;
  children: ReactNode;
  footer?: ReactNode;
  width?: string;
  testId?: string;
}) {
  const titleId = useId();

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.stopPropagation();
        onClose();
      }
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [onClose]);

  return (
    <div
      className="fixed inset-0 z-[70] flex items-center justify-center bg-slate-900/[0.34] p-5 max-md:p-2"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        data-testid={testId}
        className={`flex max-h-[calc(100dvh-40px)] w-full ${width} flex-col overflow-hidden rounded-[14px] border border-slate-200 bg-white shadow-[0_12px_32px_rgb(15_23_42/0.14)] max-md:max-h-[calc(100dvh-1rem)]`}
      >
        <div className="flex shrink-0 items-start justify-between gap-3 border-b border-gray-200 px-5 py-4 max-md:px-4">
          <div className="min-w-0">
            <h2 id={titleId} className="m-0 break-words text-base font-semibold text-slate-900">{title}</h2>
            {subtitle && <div className="mt-[3px] text-[12.5px] text-slate-500">{subtitle}</div>}
          </div>
          <button type="button" aria-label={closeLabel} title={closeLabel} onClick={onClose} className={`${ICON_BTN} -mr-2 -mt-1`}>
            <X className="h-[18px] w-[18px]" />
          </button>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4 text-[13px] text-slate-900 max-md:px-4">{children}</div>
        {footer && (
          <div className="flex shrink-0 flex-wrap items-center justify-end gap-2 border-t border-gray-200 bg-slate-50 px-5 py-3 max-md:px-4">
            {footer}
          </div>
        )}
      </div>
    </div>
  );
}

export const BUTTON_SECONDARY = BTN;
export const BUTTON_PRIMARY = BTN_PRIMARY;
export const SELECT_CLASS = INPUT;
