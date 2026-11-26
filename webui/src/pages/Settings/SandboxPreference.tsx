import { useCallback, useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  Container,
  Copy,
  Info,
  Loader2,
  RefreshCw,
  type LucideIcon,
} from 'lucide-react';
import { useToast } from '@/components/common/Toast';
import { sandboxConfigApi, type SandboxConfig } from '@/api/sandboxConfig';
import { copyText } from '@/utils/clipboard';
import { extractErrorMessage } from '@/utils/error';
import { PreferenceRow, PreferenceSwitch } from './PreferenceControls';

type Tone = 'ok' | 'warning' | 'info';

interface SandboxStatus {
  tone: Tone;
  text: string;
  /** A command the administrator runs on the server to get there. */
  command?: string;
  /** Docker's own line, shown as it is. */
  detail?: string;
}

const TONES: Record<Tone, { icon: LucideIcon; className: string }> = {
  ok: { icon: CheckCircle2, className: 'text-green-700 dark:text-green-400' },
  warning: { icon: AlertTriangle, className: 'text-amber-700 dark:text-amber-400' },
  info: { icon: Info, className: 'text-zinc-600 dark:text-zinc-300' },
};

/** Why enabling was refused, in the reader's language; Docker's own line is `reason`. */
const REFUSAL_KEYS: Record<string, string> = {
  engine_unavailable: 'sandboxRefusedEngine',
  image_unavailable: 'sandboxRefusedImage',
  smoke_failed: 'sandboxRefusedSmoke',
  overridden: 'sandboxRefusedOverridden',
};

type Translate = (key: string, options?: Record<string, unknown>) => string;

function describeStatus(config: SandboxConfig, t: Translate): SandboxStatus {
  const { engine, image, imageState, installCommand, startCommand, account, enabled, bundleAvailable } = config;
  const detail = engine.detail || undefined;
  if (engine.state !== 'ready') {
    // With sandbox mode on, a tool whose sandbox cannot be prepared is refused.
    const prefix = enabled ? `${t('sandboxEnabledButUnavailable')} ` : '';
    switch (engine.state) {
      case 'not_installed':
        if (installCommand) {
          return { tone: 'warning', text: prefix + t('sandboxNotInstalledPackaged'), command: installCommand };
        }
        // The package carries a Docker, but the install is not root's own: no script in it is
        // one to tell root to run. The administrator installs from the package itself.
        return { tone: 'warning', text: prefix + t(bundleAvailable ? 'sandboxNotInstalledPackagedAdmin' : 'sandboxNotInstalled') };
      case 'not_running':
        return { tone: 'warning', text: prefix + t('sandboxNotRunning'), command: startCommand || undefined, detail };
      case 'permission_denied':
        return {
          tone: 'warning',
          text: prefix + t('sandboxPermissionDenied', { account: account || '' }),
          command: account ? `sudo usermod -aG docker ${account}` : undefined,
          detail,
        };
      case 'not_responding':
        return { tone: 'warning', text: prefix + t('sandboxNotResponding'), detail };
      default:
        return { tone: 'warning', text: prefix + t('sandboxEngineError'), detail };
    }
  }
  const version = engine.version || '';
  if (imageState === 'bundled') {
    return { tone: enabled ? 'ok' : 'info', text: t('sandboxReadyImagePackaged', { version, image }) };
  }
  if (imageState === 'missing') {
    return { tone: 'warning', text: t('sandboxReadyImageMissing', { version, image }) };
  }
  return { tone: 'ok', text: t('sandboxReady', { version, image }) };
}

function CommandLine({ command, t }: { command: string; t: Translate }) {
  const [copied, setCopied] = useState(false);
  const timer = useRef<number | null>(null);

  useEffect(() => () => {
    if (timer.current !== null) window.clearTimeout(timer.current);
  }, []);

  const copy = async () => {
    try {
      await copyText(command);
      setCopied(true);
      if (timer.current !== null) window.clearTimeout(timer.current);
      timer.current = window.setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false);
    }
  };

  return (
    <div className="mt-2 flex items-start gap-2 rounded-lg border border-zinc-200 bg-zinc-50 py-1.5 pl-3 pr-1.5 dark:border-zinc-800 dark:bg-zinc-950">
      {/* A span, not <code>: the dark theme gives every <code> a background of its own. */}
      <span className="min-w-0 flex-1 select-all break-words py-1 font-mono text-xs text-zinc-800 dark:text-zinc-200">
        {command}
      </span>
      <button
        type="button"
        onClick={() => void copy()}
        title={copied ? t('sandboxCommandCopied') : t('sandboxCopyCommand')}
        aria-label={copied ? t('sandboxCommandCopied') : t('sandboxCopyCommand')}
        className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-md text-zinc-500 transition-colors hover:bg-zinc-200 hover:text-zinc-950 dark:text-zinc-400 dark:hover:bg-zinc-800 dark:hover:text-zinc-50"
      >
        {copied
          ? <Check aria-hidden="true" className="h-4 w-4" />
          : <Copy aria-hidden="true" className="h-4 w-4" />}
      </button>
    </div>
  );
}

/**
 * "Run in sandbox mode": tools run in a Docker container instead of on the
 * server. Shows whether this server's Docker can do that, and what an
 * administrator does on the server when it cannot.
 */
export default function SandboxPreference() {
  const { t } = useTranslation('nav');
  const { error: showToastError, success: showToastSuccess } = useToast();
  const [config, setConfig] = useState<SandboxConfig | null>(null);
  const [checking, setChecking] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const check = useCallback(async () => {
    setChecking(true);
    try {
      const next = await sandboxConfigApi.get();
      if (!mounted.current) return;
      setConfig(next);
      setLoadError(null);
    } catch (err: unknown) {
      if (!mounted.current) return;
      setLoadError(extractErrorMessage(err, ''));
    } finally {
      if (mounted.current) setChecking(false);
    }
  }, []);

  useEffect(() => {
    void check();
  }, [check]);

  const toggle = async () => {
    if (!config) return;
    const next = !config.enabled;
    setSaving(true);
    try {
      const saved = await sandboxConfigApi.update(next);
      if (!mounted.current) return;
      setConfig(saved);
      if (saved.enabled === next) {
        showToastSuccess(t(next ? 'sandboxEnabled' : 'sandboxDisabled'));
      } else {
        // What the server reports is what is in effect; never say it changed when it did not.
        showToastError(t(next ? 'sandboxEnableFailed' : 'sandboxDisableFailed'), t('sandboxRefusedOverridden'));
      }
    } catch (err: unknown) {
      if (!mounted.current) return;
      const refusal = (err as { response?: { data?: { message?: unknown } } })?.response?.data?.message as
        | { code?: string; reason?: string }
        | string
        | undefined;
      const code = typeof refusal === 'object' && refusal ? refusal.code : undefined;
      const reason = typeof refusal === 'object' && refusal ? refusal.reason : undefined;
      const key = code ? REFUSAL_KEYS[code] : undefined;
      showToastError(
        t(next ? 'sandboxEnableFailed' : 'sandboxDisableFailed'),
        key ? [t(key, { image: config.image }), reason].filter(Boolean).join(' ') : extractErrorMessage(err, ''),
      );
      // What stopped it (Docker gone, the image missing) is what the status line should say now.
      void check();
    } finally {
      if (mounted.current) setSaving(false);
    }
  };

  const status = config ? describeStatus(config, t) : null;
  const tone = status ? TONES[status.tone] : null;
  const unavailable = Boolean(config && !config.enabled && config.engine.state !== 'ready');

  const details = (
    <div className="mt-3" aria-live="polite">
      {saving && config && !config.enabled ? (
        <p className="flex items-start gap-2 text-sm text-zinc-600 dark:text-zinc-300">
          <Loader2 aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0 animate-spin" />
          <span>{t('sandboxPreparing')}</span>
        </p>
      ) : status && tone ? (
        <>
          <p className={`flex items-start gap-2 text-sm ${tone.className}`}>
            <tone.icon aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0" />
            <span className="min-w-0">{status.text}</span>
          </p>
          {status.command && <CommandLine command={status.command} t={t} />}
          {status.detail && (
            <p className="mt-2 break-words font-mono text-xs text-zinc-500 dark:text-zinc-400">
              {status.detail}
            </p>
          )}
        </>
      ) : loadError !== null ? (
        <p className={`flex items-start gap-2 text-sm ${TONES.warning.className}`}>
          <AlertTriangle aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0" />
          <span className="min-w-0">{[t('sandboxLoadFailed'), loadError].filter(Boolean).join(' ')}</span>
        </p>
      ) : (
        <p className="flex items-start gap-2 text-sm text-zinc-500 dark:text-zinc-400">
          <Loader2 aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0 animate-spin" />
          <span>{t('sandboxChecking')}</span>
        </p>
      )}
      {(config || loadError !== null) && !saving && (
        <button
          type="button"
          onClick={() => void check()}
          disabled={checking}
          className="mt-2 inline-flex h-8 items-center gap-1.5 rounded-md border border-zinc-200 px-2.5 text-xs font-semibold text-zinc-600 transition-colors hover:bg-zinc-100 hover:text-zinc-950 disabled:cursor-wait disabled:opacity-60 dark:border-zinc-800 dark:text-zinc-300 dark:hover:bg-zinc-800 dark:hover:text-zinc-50"
        >
          <RefreshCw aria-hidden="true" className={`h-3.5 w-3.5 ${checking ? 'animate-spin' : ''}`} />
          {t('sandboxRecheck')}
        </button>
      )}
    </div>
  );

  return (
    <PreferenceRow
      icon={Container}
      title={t('sandboxMode')}
      description={t('sandboxModeDescription')}
      details={details}
    >
      <PreferenceSwitch
        checked={Boolean(config?.enabled)}
        disabled={!config || checking || saving || unavailable}
        unavailable={unavailable && !checking && !saving}
        label={t('sandboxMode')}
        onChange={() => void toggle()}
      />
    </PreferenceRow>
  );
}
