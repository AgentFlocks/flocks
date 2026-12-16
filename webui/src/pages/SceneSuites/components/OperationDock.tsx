import { AlertTriangle, CheckCircle2, Circle, Clock, Download, Loader2, RefreshCw, ShieldCheck, Trash2, X, XCircle } from 'lucide-react';
import { useEffect, useRef } from 'react';
import { useTranslation } from 'react-i18next';
import type { HubInstallProgressEvent, HubInstallProgressItem } from '@/api/hub';
import { isRemoval, runningKey, type OperationKind } from '../model';

export type StepStatus = 'pending' | 'running' | 'success' | 'failed';

export interface OperationStep {
  id: string;
  status: StepStatus;
  at?: number;
}

export interface OperationProgress {
  key: string;
  suiteId: string;
  name: string;
  kind: OperationKind;
  version?: string | null;
  status: 'running' | 'success' | 'failed' | 'cancelled';
  steps: OperationStep[];
  items: HubInstallProgressItem[];
  message?: string | null;
  /** Refused because another install, update or uninstall of the scene is running: nothing was done. */
  busy?: boolean;
  visible: boolean;
  startedAt: number;
}

const STEPS: Record<OperationKind, string[]> = {
  install: ['check', 'parse', 'deps', 'install', 'register'],
  update: ['check', 'parse', 'update', 'keepConfig'],
  uninstall: ['check', 'removeParts', 'removeEntry'],
  uninstallDelete: ['check', 'removeParts', 'removeEntry', 'deletePackage'],
  delete: ['check', 'deletePackage'],
};

const SUCCESS_HINT: Record<OperationKind, string> = {
  install: 'progress.installedHint',
  update: 'progress.updateHint',
  uninstall: 'progress.uninstallHint',
  uninstallDelete: 'progress.deleteHint',
  delete: 'progress.deleteHint',
};

export function createOperation(kind: OperationKind, suiteId: string, name: string, version?: string | null): OperationProgress {
  const steps = STEPS[kind].map((id, index) => ({ id, status: (index === 0 ? 'running' : 'pending') as StepStatus, at: index === 0 ? Date.now() : undefined }));
  return {
    key: `${kind}:${suiteId}:${Date.now()}`,
    suiteId,
    name,
    kind,
    version,
    status: 'running',
    steps,
    items: [],
    visible: true,
    startedAt: Date.now(),
  };
}

function advanceTo(progress: OperationProgress, stepId: string): OperationProgress {
  const index = progress.steps.findIndex((step) => step.id === stepId);
  if (index < 0) return progress;
  const now = Date.now();
  return {
    ...progress,
    steps: progress.steps.map((step, position) => {
      if (position < index && step.status !== 'success') return { ...step, status: 'success', at: step.at ?? now };
      if (position === index && step.status === 'pending') return { ...step, status: 'running', at: now };
      return step;
    }),
  };
}

export function completeOperation(progress: OperationProgress, message?: string | null): OperationProgress {
  const now = Date.now();
  return {
    ...progress,
    status: 'success',
    message: message ?? progress.message,
    steps: progress.steps.map((step) => ({ ...step, status: 'success', at: step.status === 'success' ? step.at : now })),
  };
}

/**
 * The operation ended without finishing. *busy*: the scene was busy with another operation, so this
 * one did not start: told as a notice to try again later, not as a failure (no step failed).
 */
export function failOperation(progress: OperationProgress, message: string, cancelled = false, busy = false): OperationProgress {
  const now = Date.now();
  let failed = false;
  return {
    ...progress,
    status: cancelled ? 'cancelled' : 'failed',
    message,
    busy,
    visible: true,
    steps: progress.steps.map((step) => {
      if (!failed && step.status === 'running') {
        failed = true;
        return busy ? { ...step, status: 'pending', at: undefined } : { ...step, status: 'failed', at: now };
      }
      return step;
    }),
  };
}

/** Apply one event of the hub's install/update stream. */
export function applyStreamEvent(progress: OperationProgress, event: HubInstallProgressEvent): OperationProgress {
  if (event.event === 'start') {
    const next = advanceTo(progress, progress.kind === 'install' ? 'deps' : 'update');
    return { ...next, items: event.items?.length ? event.items : next.items };
  }
  if (event.event === 'item' && event.item) {
    const item = event.item;
    const items = progress.items.some((current) => current.type === item.type && current.id === item.id)
      ? progress.items.map((current) => (current.type === item.type && current.id === item.id ? { ...current, ...item } : current))
      : [...progress.items, item];
    const next = advanceTo(progress, progress.kind === 'install' ? 'install' : 'update');
    return { ...next, items };
  }
  if (event.event === 'complete') {
    return advanceTo(progress, progress.kind === 'install' ? 'register' : 'keepConfig');
  }
  if (event.event === 'error') return failOperation(progress, event.message || '');
  return progress;
}

export function advanceOperation(progress: OperationProgress, stepId: string): OperationProgress {
  return advanceTo(progress, stepId);
}

function time(at?: number): string {
  if (!at) return '';
  return new Date(at).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'Asia/Shanghai' });
}

function StepIcon({ status }: { status: StepStatus | HubInstallProgressItem['status'] }) {
  if (status === 'running' || status === 'installing') {
    return <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-sky-600 motion-reduce:animate-none" aria-hidden="true" />;
  }
  if (status === 'success' || status === 'installed' || status === 'completed' || status === 'skipped') {
    return <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-green-600" aria-hidden="true" />;
  }
  if (status === 'failed') return <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-red-600" aria-hidden="true" />;
  return <Circle className="h-3.5 w-3.5 shrink-0 text-gray-300" aria-hidden="true" />;
}

const KIND_ICON = { install: Download, update: RefreshCw, uninstall: Trash2, uninstallDelete: Trash2, delete: Trash2 } as const;

/** How long the card of a finished operation stays before it closes by itself. */
export const AUTO_CLOSE_MS = 3000;

function OperationCard({ progress, onClose, onRetry }: {
  progress: OperationProgress;
  onClose: () => void;
  onRetry?: () => void;
}) {
  const { t } = useTranslation('sceneSuites');
  // A finished operation asks nothing of the user: its card closes by itself after a moment. One
  // that failed or was interrupted stays until closed (its reason is to be read, it may be retried).
  // Not held open by the pointer: the window comes up over the bottom-right cards, often right
  // under the pointer that just pressed 安装 there, and would then never close by itself.
  const close = useRef(onClose);
  close.current = onClose;
  useEffect(() => {
    if (progress.status !== 'success') return undefined;
    const timer = window.setTimeout(() => close.current(), AUTO_CLOSE_MS);
    return () => window.clearTimeout(timer);
  }, [progress.status]);
  const KindIcon = KIND_ICON[progress.kind];
  const done = progress.steps.filter((step) => step.status === 'success').length;
  const total = progress.steps.length;
  const tone = progress.status === 'success' ? 'text-green-700 bg-green-50 border-green-200'
    : progress.busy ? 'text-amber-700 bg-amber-50 border-amber-200'
    : progress.status === 'failed' ? 'text-red-700 bg-red-50 border-red-200'
      : progress.status === 'cancelled' ? 'text-gray-600 bg-gray-50 border-gray-200'
        : 'text-amber-700 bg-amber-50 border-amber-200';
  const statusText = progress.status === 'running'
    ? t(`progress.${runningKey(progress.kind)}`)
    : progress.status === 'success'
      ? t(`progress.${progress.kind}Success`)
      : progress.busy ? t('progress.busy') : t(`progress.${progress.status}`);
  // Red is for what failed: an operation under way shows the blue of its running step.
  const barTone = progress.busy ? 'bg-gray-300'
    : progress.status === 'failed' ? 'bg-red-500' : progress.status === 'success' ? 'bg-green-600' : 'bg-sky-500';
  return (
    <section aria-label={`${progress.name} ${t(`progress.${progress.kind}`)}`} className="border-t border-gray-100 first:border-t-0">
      <div className="flex items-start justify-between gap-2 px-4 pt-3">
        <div className="flex min-w-0 items-start gap-2.5">
          <span className="mt-0.5 inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-md bg-green-50 text-green-700">
            <KindIcon className="h-4 w-4" aria-hidden="true" />
          </span>
          <div className="min-w-0">
            <p className="truncate text-sm font-semibold text-gray-900">{progress.name}</p>
            <p className="text-xs text-gray-500">
              {t(`progress.${progress.kind}`)}{progress.version ? ` · v${progress.version}` : ''}
            </p>
          </div>
        </div>
        <span className={`inline-flex shrink-0 items-center gap-1 rounded border px-1.5 py-0.5 text-[11px] font-medium ${tone}`}>
          {progress.status === 'running' ? <Loader2 className="h-3 w-3 animate-spin motion-reduce:animate-none" aria-hidden="true" />
            : progress.status === 'success' ? <CheckCircle2 className="h-3 w-3" aria-hidden="true" />
              : progress.busy ? <Clock className="h-3 w-3" aria-hidden="true" />
                : progress.status === 'failed' ? <XCircle className="h-3 w-3" aria-hidden="true" /> : null}
          {statusText}
        </span>
      </div>
      <div className="px-4 pt-3">
        <div className="mb-1 flex justify-between text-xs text-gray-500">
          <span>{progress.status === 'success' ? t('progress.allDone') : t(`progress.steps.${progress.steps.find((step) => step.status === 'running')?.id ?? progress.steps[0].id}`)}</span>
          <span>{done}/{total}</span>
        </div>
        <div className="h-1.5 w-full overflow-hidden rounded-full bg-gray-100" role="progressbar" aria-valuemin={0} aria-valuemax={total} aria-valuenow={done}>
          <div className={`h-full rounded-full transition-all ${barTone}`} style={{ width: `${(done / total) * 100}%` }} />
        </div>
        <ol className="mt-2 space-y-1 text-xs">
          {progress.steps.map((step) => (
            <li key={step.id} className="flex items-center justify-between gap-2">
              <span className={`flex items-center gap-1.5 ${step.status === 'success' ? 'text-green-700' : step.status === 'failed' ? 'text-red-700' : 'text-gray-600'}`}>
                <StepIcon status={step.status} />
                {t(`progress.steps.${step.id}`)}
              </span>
              <span className="shrink-0 text-gray-400">
                {time(step.at)} {step.status === 'success' ? t('progress.stepDone') : step.status === 'running' ? t('progress.running') : step.status === 'failed' ? t('progress.failed') : ''}
              </span>
            </li>
          ))}
        </ol>
      </div>
      {!isRemoval(progress.kind) && (
        <div className="mt-2 border-t border-gray-100 px-4 py-2 text-xs">
          <p className="mb-1 font-semibold text-gray-700">{t('progress.components')}</p>
          {progress.items.length === 0 ? (
            <p className="text-gray-400">{t('progress.componentsPending')}</p>
          ) : (
            <ul className="max-h-36 space-y-1 overflow-y-auto">
              {progress.items.map((item) => (
                <li key={`${item.type}:${item.id}`}>
                  <div className="flex items-center justify-between gap-2">
                    <span className="flex min-w-0 items-center gap-1.5 text-gray-700">
                      <StepIcon status={item.status} />
                      <span className="truncate">{item.nameCn || item.name || item.id}</span>
                      <span className="text-gray-400">{item.type}</span>
                    </span>
                    <span className="shrink-0 text-gray-500">{t(`progress.itemStatus.${item.status}`)}</span>
                  </div>
                  {item.status === 'failed' && item.message && <p className="ml-5 text-red-600">{item.message}</p>}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
      <div className="px-4 pb-3">
        {progress.message && progress.status !== 'success' && (
          <p className={`mt-2 flex items-start gap-1.5 rounded-md px-2 py-1.5 text-xs ${progress.busy ? 'bg-amber-50 text-amber-800' : 'bg-red-50 text-red-700'}`}>
            {progress.busy
              ? <Clock className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
              : <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />}
            {progress.message}
          </p>
        )}
        {progress.status === 'success' && (
          <p className="mt-2 flex items-start gap-1.5 rounded-md bg-green-50 px-2 py-1.5 text-xs text-green-800">
            <ShieldCheck className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
            {t(SUCCESS_HINT[progress.kind])}
          </p>
        )}
        <div className="mt-2 flex justify-end gap-2">
          {progress.status === 'failed' && onRetry && (
            <button type="button" onClick={onRetry} className="inline-flex items-center gap-1 rounded-md border border-gray-200 px-2.5 py-1 text-xs text-gray-700 hover:bg-gray-50">
              <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
              {t('progress.retry')}
            </button>
          )}
          <button type="button" onClick={onClose} className="text-xs text-gray-500 hover:text-gray-800">{t('progress.close')}</button>
        </div>
      </div>
    </section>
  );
}

/**
 * The bottom-right window of install, update and uninstall progress. Closing
 * it hides the card only: the operation keeps running, and 查看进度 shows it again.
 * The card of an operation that succeeded closes by itself (see ``AUTO_CLOSE_MS``).
 */
export default function OperationDock({ operations, onHide, onRetry }: {
  operations: OperationProgress[];
  onHide: (key: string) => void;
  onRetry: (progress: OperationProgress) => void;
}) {
  const { t } = useTranslation('sceneSuites');
  const visible = operations.filter((operation) => operation.visible);
  if (visible.length === 0) return null;
  const kinds = new Set(visible.map((operation) => operation.kind));
  const title = kinds.size === 1 ? t(`progress.${visible[0].kind}`) : t('progress.install');
  return (
    // Above the drawer's backdrop (z-40) but under the drawer itself (z-50): an
    // open detail or workbench keeps its message box and send button reachable.
    <aside
      aria-live="polite"
      data-testid="scene-operation-dock"
      className="fixed bottom-4 right-4 z-[45] w-[min(420px,calc(100vw-2rem))] overflow-hidden rounded-xl border border-gray-200 bg-white shadow-2xl"
    >
      <header className="flex items-center justify-between border-b border-gray-100 px-4 py-2.5">
        <span className="flex items-center gap-2 text-sm font-semibold text-gray-900">
          <Download className="h-4 w-4" aria-hidden="true" />
          {title}
        </span>
        <button
          type="button"
          aria-label={t('progress.close')}
          onClick={() => visible.forEach((operation) => onHide(operation.key))}
          className="rounded p-1 text-gray-400 hover:bg-gray-100 hover:text-gray-700"
        >
          <X className="h-4 w-4" aria-hidden="true" />
        </button>
      </header>
      <div className="max-h-[70vh] overflow-y-auto">
        {visible.map((operation) => (
          <OperationCard
            key={operation.key}
            progress={operation}
            onClose={() => onHide(operation.key)}
            onRetry={!isRemoval(operation.kind) || operation.status === 'failed' ? () => onRetry(operation) : undefined}
          />
        ))}
      </div>
    </aside>
  );
}
