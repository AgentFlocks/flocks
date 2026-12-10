import { useState, useEffect, useCallback, useRef } from 'react';
import { createPortal } from 'react-dom';
import {
  X,
  RefreshCw,
  ArrowUpCircle,
  CheckCircle,
  XCircle,
  Loader2,
  Sparkles,
  Container,
  HardDrive,
  BellOff,
  ShieldCheck,
} from 'lucide-react';
import NoticeCard, { NoticePrimaryAction } from './NoticeCard';
import { useTranslation } from 'react-i18next';
import {
  checkUpdate,
  applyUpdate,
  IncompleteUpdateError,
  UpdateStreamTimeoutError,
  VersionInfo,
  UpdateProgress,
  DEFAULT_UPDATE_CHANNEL,
  type UpgradeHandoffProgress,
} from '@/api/update';
import { checkRestartReadiness } from '@/utils/restartPolling';
import { formatProductVersion } from '@/utils/productVersion';
import UpgradeHandoffSteps, { useHandoffFailureMessage } from './UpgradeHandoffSteps';
import UpgradeFailureDetails, { failureOfEnterpriseUpgrade, failureOfReleaseUpdate, type UpgradeFailure } from './UpgradeFailureDetails';
import { ENTERPRISE_UPDATE_CHANNEL, UPDATE_DISMISSED_KEY, buildUpdateDismissalKey } from '@/utils/updateDismissal';
import { withReleaseUpdate, type ReleaseUpdateSource } from '@/utils/releaseUpdate';
import { extractErrorMessage, isServiceRefusal } from '@/utils/error';
import { ENTERPRISE_UPGRADE_PAGE, EnterpriseUpgradeRefused, enterpriseUpgradeApi, enterpriseVersionInfo, type EnterpriseUpgradeState } from '@/api/enterpriseUpgrade';

// ------------------------------------------------------------------ //

const HEALTH_POLL_INTERVAL = 2000;
const HEALTH_POLL_TIMEOUT = 5 * 60 * 1000;
// Upper bound while the upgrade handoff keeps answering; each of its steps times out within 5 minutes.
const HANDOFF_MAX_WAIT = 30 * 60 * 1000;
// The row of the dialog each step of a failed upgrade to the enterprise edition belongs to.
const ENTERPRISE_FAILED_STAGE: Record<string, UpdateProgress['stage']> = { download: 'fetching', install: 'restarting' };

export { UPDATE_DISMISSED_KEY };

// Versions on screen are written one way: v<year>.<month>.<day>.<build> (utils/productVersion).
function formatUpdateVersion(version?: string | null): string {
  return formatProductVersion(version) ?? '—';
}

function clampPercent(value?: number | null): number | null {
  if (typeof value !== 'number' || Number.isNaN(value)) {
    return null;
  }
  return Math.max(0, Math.min(100, Math.round(value)));
}

function formatBytes(value?: number | null): string {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) {
    return '—';
  }
  const units = ['B', 'KB', 'MB', 'GB'];
  let size = value;
  let unitIndex = 0;
  while (size >= 1024 && unitIndex < units.length - 1) {
    size /= 1024;
    unitIndex += 1;
  }
  const precision = unitIndex === 0 || size >= 10 ? 0 : 1;
  return `${size.toFixed(precision)} ${units[unitIndex]}`;
}

/** A machine with an enterprise licence: its update is the new enterprise edition, from Console. */
export interface EnterpriseUpdate {
  /** Where the installer puts it (flocks.updater.enterprise.install_dir). */
  installRoot: string;
  /** This server may run the installer; otherwise the Flocks Pro page says what root has to run. */
  canStart: boolean;
}

interface UpdateModalProps {
  initialInfo?: VersionInfo | null;
  forceInitialCheck?: boolean;
  /** Update channel to check and apply; unset means the default channel. */
  channel?: string;
  enterprise?: EnterpriseUpdate | null;
  /** Asks the machine again whether it goes by an enterprise licence still good, before each check
   * the dialog makes: one that lapsed (or was taken) while the dialog was open is not checked on its
   * old footing. Without it, `enterprise` as given. */
  resolveEnterprise?: () => Promise<EnterpriseUpdate | null>;
  /** A build whose releases its own core installs: how a managed install applies one. */
  releaseUpdate?: ReleaseUpdateSource;
  canUpgrade?: boolean;
  onClose: () => void;
  onDismiss?: () => void;
  onPresented?: () => void;
}

export default function UpdateModal({
  initialInfo,
  forceInitialCheck = false,
  channel = DEFAULT_UPDATE_CHANNEL,
  enterprise = null,
  resolveEnterprise,
  releaseUpdate,
  canUpgrade = true,
  onClose,
  onDismiss,
  onPresented,
}: UpdateModalProps) {
  useEffect(() => { onPresented?.(); }, [onPresented]);
  const { t, i18n } = useTranslation('update');
  const [info, setInfo] = useState<VersionInfo | null>(initialInfo ?? null);
  const [checking, setChecking] = useState(false);
  const [upgrading, setUpgrading] = useState(false);
  // Keeps the progress card up after an upgrade that failed before any step
  // arrived, so its error stays on screen.
  const [upgradeAttempted, setUpgradeAttempted] = useState(false);
  const [steps, setSteps] = useState<UpdateProgress[]>([]);
  const [error, setError] = useState<string | null>(initialInfo?.error ?? null);
  // Where a failed upgrade stopped, when what failed said; `error` is the plain text of the rest.
  const [failure, setFailure] = useState<UpgradeFailure | null>(null);
  const [failedStage, setFailedStage] = useState<UpdateProgress['stage'] | null>(null);
  // A release update that ended with the release not coming up: asked for again as usual it is
  // refused, so the administrator may confirm a retry of that update (its outcome id), and is confirming it.
  const [retryRequestId, setRetryRequestId] = useState<string | null>(null);
  const [confirmingRetry, setConfirmingRetry] = useState(false);
  const [installLog, setInstallLog] = useState<string | null>(null);
  const lastStageRef = useRef<UpdateProgress['stage'] | null>(null);
  const [restarting, setRestarting] = useState(false);
  const [handoffProgress, setHandoffProgress] = useState<UpgradeHandoffProgress | null>(null);
  const describeHandoffFailure = useHandoffFailureMessage();
  const progressTokenRef = useRef<string | null>(null);
  const modalTitle = t('title');
  const currentDisplayVersion = info?.current_version || null;
  const latestDisplayVersion = info?.latest_version || null;
  // useRef avoids stale closure: the `restarting` value inside async callbacks
  // always reflects the latest state even after re-renders.
  const restartingRef = useRef(false);
  const restartFailureReasonRef = useRef('');
  const setRestartingSync = (val: boolean) => {
    restartingRef.current = val;
    setRestarting(val);
  };

  const fetchVersion = useCallback(async (force = false) => {
    setChecking(true);
    setError(null);
    try {
      const enterpriseNow = resolveEnterprise ? await resolveEnterprise() : enterprise;
      const data = enterpriseNow
        ? await enterpriseVersionInfo(t('checkFailed'))
        : await withReleaseUpdate(await checkUpdate(i18n.language, channel, force), releaseUpdate);
      setInfo(data);
      if (data.error) setError(data.error);
    } catch (e: any) {
      setError(e.message ?? t('checkFailed'));
    } finally {
      setChecking(false);
    }
  }, [channel, enterprise, i18n.language, releaseUpdate, resolveEnterprise, t]);

  useEffect(() => {
    if (!initialInfo) {
      void fetchVersion(forceInitialCheck);
    }
  }, [fetchVersion, forceInitialCheck, initialInfo]);

  const addInstallStep = () => {
    setSteps((prev) => (prev.some((step) => step.stage === 'restarting') ? prev : [...prev, { stage: 'restarting', message: '', success: null }]));
  };

  const showFailure = (ended: UpgradeFailure, stage: UpdateProgress['stage'] | null) => {
    setFailure(ended);
    setError(ended.reason || t('upgradeFailed'));
    setFailedStage(stage);
    if (stage) {
      // The step that failed is on screen, as a failed step, even when it failed as it began.
      setSteps((prev) => (prev.some((step) => step.stage === stage) ? prev : [...prev, { stage, message: '', success: false }]));
    }
  };

  // The installer runs apart from this server and stops it on the way. What answers here next says
  // how it went: this open edition again, with why it failed, or the enterprise edition, for which
  // this machine is no longer one to upgrade. Not answering just now says neither.
  const pollEnterpriseUntilReady = (started: EnterpriseUpgradeState) => {
    const startedAt = Date.now();
    let lastKnown = started;
    setInstallLog(started.log ?? null);
    const unlock = (ended: UpgradeFailure) => {
      showFailure(ended, ENTERPRISE_FAILED_STAGE[ended.step ?? ''] ?? 'restarting');
      setRestartingSync(false);
      setUpgrading(false);
    };
    const poll = async () => {
      if (Date.now() - startedAt > HANDOFF_MAX_WAIT) {
        // Whatever it was doing when last heard of, and where its log is: the server is not answering.
        unlock({
          ...failureOfEnterpriseUpgrade(lastKnown),
          step: 'install',
          reason: t('restartTimeout', { reason: t('restartUnknown') }),
          recovery: 'unknown',
        });
        return;
      }
      try {
        const situation = await enterpriseUpgradeApi.situation();
        // Something else answering on the port (what is holding it, say) is no answer: only this server says so.
        if (situation?.available === false || situation?.upgrade?.phase === 'finished') {
          window.location.reload();
          return;
        }
        // Another window or the terminal started another: how that one ends is not how this one did.
        if (started.attempt && situation?.upgrade && situation.upgrade.attempt !== started.attempt) {
          unlock({ ...failureOfEnterpriseUpgrade(lastKnown), step: 'install', reason: t('failure.superseded'), recovery: 'unknown' });
          return;
        }
        if (situation?.upgrade) lastKnown = situation.upgrade;
        if (situation?.upgrade?.log) setInstallLog(situation.upgrade.log);
        if (situation?.upgrade?.phase === 'failed') {
          const ended = failureOfEnterpriseUpgrade(situation.upgrade);
          unlock(ended);
          return;
        }
        if (situation?.upgrade?.phase === 'installing') addInstallStep();
      } catch (e: any) {
        // Refused rather than out of reach: another build answers here now (a new sign-in, say).
        const refused = typeof e?.response?.status === 'number' && e.response.status < 500;
        if (refused && (await checkRestartReadiness(null)).ready) {
          window.location.reload();
          return;
        }
      }
      setTimeout(() => {
        void poll();
      }, HEALTH_POLL_INTERVAL);
    };
    setTimeout(() => {
      void poll();
    }, 1500);
  };

  // Installed apart from this server, which stays up until the install restarts it: that it answers
  // says nothing. The source says how it went; asked through the restart, as the Flocks Pro page does.
  const pollReleaseUntilEnded = (source: ReleaseUpdateSource, token: string) => {
    const startedAt = Date.now();
    const unlock = (ended: UpgradeFailure) => {
      showFailure(ended, 'restarting');
      setRestartingSync(false);
      setUpgrading(false);
    };
    const poll = async () => {
      if (Date.now() - startedAt > HANDOFF_MAX_WAIT) {
        unlock({ reason: t('restartTimeout', { reason: t('restartUnknown') }), recovery: 'unknown' });
        return;
      }
      try {
        const outcome = await source.outcome(token);
        if (outcome.state === 'done') {
          window.location.reload();
          return;
        }
        if (outcome.state === 'failed' || outcome.state === 'stalled' || outcome.state === 'unknown') {
          setRetryRequestId(outcome.state === 'failed' && outcome.retryable === true && outcome.id ? outcome.id : null);
          unlock(failureOfReleaseUpdate(outcome, t('upgradeFailed')));
          return;
        }
      } catch (e: any) {
        // Out of reach, or a proxy answering for the service while it restarts (a 502 or 503 page
        // on most, a 404 on some): keep asking. The service's own refusal (signed out, say)
        // comes in its own JSON and will not change.
        if (isServiceRefusal(e)) {
          unlock({ reason: extractErrorMessage(e, t('upgradeFailed')) });
          return;
        }
      }
      setTimeout(() => {
        void poll();
      }, HEALTH_POLL_INTERVAL);
    };
    setTimeout(() => {
      void poll();
    }, 1500);
  };

  const handleEnterpriseUpgrade = async () => {
    if (!enterprise?.canStart) {
      window.location.assign(ENTERPRISE_UPGRADE_PAGE);
      return;
    }
    setUpgrading(true);
    setUpgradeAttempted(true);
    setSteps([]);
    setError(null);
    setFailure(null);
    setFailedStage(null);
    // What the server recorded of this attempt says more than the message its stream ended with; an
    // earlier attempt's record is not this one's.
    let attempt: string | null = null;
    const stopped = async (message: string | null | undefined, refused: boolean) => {
      let recorded: EnterpriseUpgradeState | null = null;
      let answered = false;
      if (attempt) {
        try {
          const { upgrade } = await enterpriseUpgradeApi.situation();
          answered = true;
          if (upgrade?.attempt === attempt) recorded = upgrade;
        } catch {
          // Not answering just now: what the stream said is all there is.
        }
      }
      // The stream went and the attempt goes on: how it ends is still to come.
      if (recorded && recorded.phase !== 'failed') {
        if (recorded.phase === 'installing') addInstallStep();
        setRestartingSync(true);
        pollEnterpriseUntilReady(recorded);
        return;
      }
      const reason = message || t('upgradeFailed');
      let ended: UpgradeFailure;
      if (recorded) ended = failureOfEnterpriseUpgrade(recorded, reason);
      // It began, the server said it stopped, and recorded nothing: it stopped asking Console.
      else if (attempt && refused && answered) ended = { step: 'check', reason, recovery: 'unchanged' };
      // Refused before it began: what the server said is the whole of it.
      else if (!attempt && refused) ended = { reason };
      // Nobody has said how it ended.
      else ended = { reason, recovery: 'unknown' };
      showFailure(ended, ENTERPRISE_FAILED_STAGE[ended.step ?? ''] ?? (lastStageRef.current || null));
      setUpgrading(false);
    };
    lastStageRef.current = null;
    try {
      const state = await enterpriseUpgradeApi.start((event) => {
        if (event.attempt) attempt = event.attempt;
        if (event.stage !== 'downloading') return;
        const received = event.received ?? 0;
        const total = event.total ?? null;
        lastStageRef.current = 'fetching';
        setSteps([{
          stage: 'fetching',
          message: '',
          success: null,
          downloaded_bytes: received,
          total_bytes: total,
          percent: total ? (received / total) * 100 : null,
        }]);
      });
      if (state.phase === 'installing') {
        // The server reports the download once a second: the last of it comes with this.
        setSteps((prev) => [
          ...prev.map((step) => (step.total_bytes
            ? { ...step, downloaded_bytes: step.total_bytes, percent: 100 }
            : step)),
          { stage: 'restarting', message: '', success: null },
        ]);
        setRestartingSync(true);
        pollEnterpriseUntilReady(state);
      } else if (state.phase === 'finished') {
        window.location.reload();
      } else if (state.phase === 'command') {
        // Downloaded, and root has to run it: that page shows what to run.
        window.location.assign(ENTERPRISE_UPGRADE_PAGE);
      } else {
        await stopped(state.message, true);
      }
    } catch (e: any) {
      await stopped(e?.message, e instanceof EnterpriseUpgradeRefused || e?.refused === true);
    }
  };

  const handleUpgrade = useCallback(async (retryOf?: string) => {
    if (!info?.has_update || !canUpgrade || info.update_allowed === false) return;
    // The way the shown version came: a background check must not change what this button does.
    if (info.channel === ENTERPRISE_UPDATE_CHANNEL) {
      await handleEnterpriseUpgrade();
      return;
    }
    setUpgrading(true);
    setUpgradeAttempted(true);
    setSteps([]);
    setError(null);
    setFailure(null);
    setFailedStage(null);
    setRetryRequestId(null);
    setConfirmingRetry(false);
    lastStageRef.current = null;

    const viaRelease = info.deploy_mode === 'managed' ? releaseUpdate : undefined;
    try {
      const onProgress = (progress: UpdateProgress) => {
        if (progress.stage !== 'error') lastStageRef.current = progress.stage;
        setSteps((prev) => {
          const existingIndex = prev.findIndex((item) => item.stage === progress.stage);
          if (existingIndex === -1) {
            return [...prev, progress];
          }

          const next = [...prev];
          next[existingIndex] = progress;
          return next;
        });
        if (progress.stage === 'restarting') {
          restartFailureReasonRef.current = '';
          progressTokenRef.current = progress.progress_token ?? null;
          setHandoffProgress(null);
          setRestartingSync(true);
          if (viaRelease && progress.progress_token) {
            pollReleaseUntilEnded(viaRelease, progress.progress_token);
          } else {
            pollUntilReady();
          }
        }
      };
      if (viaRelease) {
        await viaRelease.start(onProgress, retryOf ? { retryOf } : undefined);
      } else {
        await applyUpdate(info.latest_version!, onProgress, i18n.language, channel);
      }
      // The stream can close without an error or a restart (e.g. nothing to upgrade):
      // stop showing the upgrade as running.
      if (!restartingRef.current) {
        setUpgrading(false);
      }
    } catch (e: any) {
      // Use the ref to avoid stale closure — restarting may have been set
      // to true by the progress callback before this catch fires.
      if (!restartingRef.current) {
        setError(e instanceof IncompleteUpdateError ? t('streamInterrupted')
          : e instanceof UpdateStreamTimeoutError ? t('streamTimeout') : e.message ?? t('upgradeFailed'));
        // The row it stopped at shows as failed; a stream's error names no step of its own.
        setFailedStage(lastStageRef.current);
        setUpgrading(false);
      } else if (e?.message) {
        restartFailureReasonRef.current = e.message;
      }
    }
  }, [canUpgrade, channel, enterprise, i18n.language, info, releaseUpdate, t]);

  const isBusy = upgrading || restarting;
  const restoring = restarting && handoffProgress?.phase === 'failed'
    && (handoffProgress.recovery === 'restoring' || handoffProgress.recovery === 'restarting');
  const enterpriseShown = info?.channel === ENTERPRISE_UPDATE_CHANNEL;
  const showProgressDialog = upgradeAttempted || upgrading || restarting || steps.length > 0;
  const safeClose = () => {
    if (isBusy) return;
    // The service restarted under this page: what is behind the dialog was loaded while it was away.
    if (handoffProgress?.recovery === 'restored' || handoffProgress?.recovery === 'restarted') {
      window.location.reload();
      return;
    }
    onClose();
  };

  const pollUntilReady = () => {
    // A handoff that answers is still working (a WebUI build alone can take minutes), so
    // each answer restarts the wait for the service, up to HANDOFF_MAX_WAIT in total.
    const restartStartedAt = Date.now();
    let lastAnswerAt = restartStartedAt;
    let lastPollFailure = '';
    // The upgrade failed and the previous version is being put back: what answers next is that version.
    let beingRestored: UpgradeHandoffProgress | null = null;
    const ended = () => {
      setRestartingSync(false);
      setUpgrading(false);
    };
    const poll = async () => {
      const now = Date.now();
      if (now - lastAnswerAt > HEALTH_POLL_TIMEOUT || now - restartStartedAt > HANDOFF_MAX_WAIT) {
        // The upgrade stream always breaks here, when the old service exits: what the polling saw says more.
        const reason = lastPollFailure || restartFailureReasonRef.current || t('restartUnknown');
        setError(t('restartTimeout', { reason }));
        ended();
        return;
      }

      const readiness = await checkRestartReadiness(progressTokenRef.current);
      if (readiness.ready) {
        if (beingRestored) {
          const restored: UpgradeHandoffProgress = {
            ...beingRestored,
            recovery: beingRestored.recovery === 'restarting' ? 'restarted' : 'restored',
          };
          setHandoffProgress(restored);
          setError(describeHandoffFailure(restored));
          ended();
          return;
        }
        window.location.reload();
        return;
      }
      const upgrade = readiness.upgrade;
      if (upgrade) {
        setHandoffProgress(upgrade);
        if (upgrade.phase === 'failed') {
          setError(describeHandoffFailure(upgrade));
          if (upgrade.recovery !== 'restoring' && upgrade.recovery !== 'restarting') {
            ended();
            return;
          }
          beingRestored = upgrade;
        }
        lastAnswerAt = Date.now();
      }
      lastPollFailure = readiness.reason || lastPollFailure;

      setTimeout(() => {
        void poll();
      }, HEALTH_POLL_INTERVAL);
    };
    setTimeout(() => {
      void poll();
    }, 1500);
  };

  const renderStep = (step: UpdateProgress, index: number) => {
    const label = enterpriseShown
      ? t(`enterpriseStageLabels.${step.stage}`, { defaultValue: step.stage })
      : t(`stageLabels.${step.stage}`, { defaultValue: step.stage });
    const restartFailed = step.stage === 'restarting' && handoffProgress?.phase === 'failed';
    const isError = step.stage === 'error' || restartFailed || step.stage === failedStage;
    const isSpinning = step.stage === 'restarting' && restarting && !restartFailed;
    const downloadPercent = clampPercent(step.percent);
    const hasDownloadProgress = step.stage === 'fetching' && typeof step.downloaded_bytes === 'number';
    const detail = step.bundle_filename || step.message;
    return (
      <div key={index} className="flex items-start gap-2.5 py-1 text-sm">
        {isError
          ? <XCircle className="mt-0.5 w-4 h-4 text-red-500 flex-shrink-0" />
          : isSpinning
          ? <Loader2 className="mt-0.5 w-4 h-4 text-blue-500 animate-spin flex-shrink-0" />
          : <CheckCircle className="mt-0.5 w-4 h-4 text-green-500 flex-shrink-0" />
        }
        <div className="min-w-0 flex-1">
          <div className="flex min-w-0 items-center gap-2">
            <span className={isError ? 'text-red-600' : 'text-gray-700'}>{label}</span>
            {!isError && !isSpinning && (
              <span className="min-w-0 truncate text-xs text-gray-400">{detail}</span>
            )}
          </div>
          {step.stage === 'restarting' && handoffProgress && <UpgradeHandoffSteps progress={handoffProgress} />}
          {hasDownloadProgress && (
            <div className="mt-1.5 max-w-xs space-y-1">
              <div className="text-xs text-gray-500">
                {downloadPercent === null
                  ? t('downloadProgressUnknown', { downloaded: formatBytes(step.downloaded_bytes) })
                  : t('downloadProgressLabel', {
                      percent: downloadPercent,
                      downloaded: formatBytes(step.downloaded_bytes),
                      total: formatBytes(step.total_bytes),
                    })}
              </div>
              <div className="h-1.5 overflow-hidden rounded-full bg-gray-100">
                <div
                  className={`h-full rounded-full bg-amber-500 transition-all ${downloadPercent === null ? 'w-1/2 animate-pulse' : ''}`}
                  style={downloadPercent === null ? undefined : { width: `${downloadPercent}%` }}
                  role="progressbar"
                  aria-valuemin={0}
                  aria-valuemax={100}
                  aria-valuenow={downloadPercent ?? undefined}
                />
              </div>
            </div>
          )}
        </div>
      </div>
    );
  };

  return createPortal(
    showProgressDialog ? (
      <>
        <div
          className="fixed inset-0 z-[90] bg-black/30"
          onClick={safeClose}
        />

        <div className="fixed inset-0 z-[100] flex items-center justify-center pointer-events-none">
          <div
            className={`pointer-events-auto w-full ${failure ? 'max-w-2xl' : 'max-w-md'} mx-4 max-h-[calc(100dvh-2rem)] overflow-y-auto bg-white rounded-2xl shadow-2xl border border-gray-200`}
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between px-4 py-3 border-b border-gray-100">
              <div className="flex items-center gap-2">
                <Sparkles className="w-4 h-4 text-gray-500" />
                <span className="text-sm font-semibold text-gray-800">{modalTitle}</span>
              </div>
              <button
                onClick={safeClose}
                disabled={isBusy}
                className="p-1 text-gray-400 hover:text-gray-600 rounded transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className="px-4 pt-4 pb-2">
              <div className="rounded-2xl border border-amber-200 bg-gradient-to-br from-amber-50 via-orange-50 to-rose-50 p-4 shadow-sm">
                <div className="flex items-start gap-3">
                  <span className="flex h-10 w-10 items-center justify-center rounded-full bg-amber-500 text-white shadow-sm">
                    <ArrowUpCircle className="h-5 w-5" />
                  </span>
                  <div className="min-w-0 flex-1">
                    <div className="text-sm font-semibold text-amber-950">
                      {restoring ? t('handoff.restoringTitle') : isBusy ? t('upgrading') : error ? t('upgradeFailed') : t('newVersionTitle')}
                    </div>
                    {latestDisplayVersion && (
                      <div className="mt-1 text-2xl font-bold text-amber-900 dark:text-amber-200">
                        {formatUpdateVersion(latestDisplayVersion)}
                      </div>
                    )}
                    {!restoring && (isBusy || !error) && (
                      <p className="mt-2 text-sm leading-6 text-amber-800">
                        {enterpriseShown ? t('enterpriseInstalling') : t('confirmUpgradeDesc')}
                      </p>
                    )}
                  </div>
                </div>
              </div>
            </div>

            {steps.length > 0 && (
              <div className="px-4 pb-3 pt-2">
                <div className="space-y-0">
                  {/* The details below say where it stopped: no row of their own for the failure. */}
                  {steps.filter((s) => !(failure && s.stage === 'error')).map((s, i) => renderStep(s, i))}
                </div>
                {restarting && !restoring && (
                  <p className="mt-2 text-xs text-gray-400">{t('restarting')}</p>
                )}
                {/* The service is down while it installs: if it does not come back, this is where to look on the machine. */}
                {restarting && installLog && (
                  <p className="mt-1 text-xs text-gray-400 [overflow-wrap:anywhere]">{t('failure.logPath')}{installLog}</p>
                )}
              </div>
            )}

            {failure ? (
              <div className="px-4 pb-3">
                <UpgradeFailureDetails failure={failure} />
              </div>
            ) : error && (
              <div className="px-4 pb-3">
                <div className="flex items-start gap-2 text-xs text-red-600 bg-red-50 rounded-lg p-2.5">
                  <XCircle className="w-3.5 h-3.5 flex-shrink-0 mt-0.5" />
                  <span className="min-w-0 [overflow-wrap:anywhere]">{error}</span>
                </div>
              </div>
            )}

            <div className="px-4 pb-4 flex items-center gap-2 flex-wrap">
              {upgrading && !restarting && (
                <span className="flex items-center gap-1.5 text-xs text-gray-500">
                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  {t('upgrading')}
                </span>
              )}

              {restarting && (
                <span className="flex items-center gap-1.5 text-xs text-blue-600">
                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  {t('waitingRestart')}
                </span>
              )}

              {!isBusy && retryRequestId && (
                <div className="w-full rounded-lg border border-amber-200 bg-amber-50 p-2.5 text-xs text-amber-800" data-testid="retry-rolled-back-release">
                  <p className="[overflow-wrap:anywhere]">{t('retryReleaseHint')}</p>
                  <div className="mt-2 flex justify-end gap-2">
                    {confirmingRetry ? (
                      <>
                        <button
                          type="button"
                          onClick={() => setConfirmingRetry(false)}
                          className="px-3 py-1.5 text-xs font-medium text-gray-600 bg-white border border-gray-200 hover:bg-gray-50 rounded-lg"
                        >
                          {t('retryReleaseCancel')}
                        </button>
                        <button
                          type="button"
                          onClick={() => void handleUpgrade(retryRequestId)}
                          className="px-3 py-1.5 text-xs font-medium text-white bg-amber-600 hover:bg-amber-700 rounded-lg"
                        >
                          {t('retryReleaseConfirm')}
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        onClick={() => setConfirmingRetry(true)}
                        className="px-3 py-1.5 text-xs font-medium text-amber-800 bg-white border border-amber-300 hover:bg-amber-100 rounded-lg"
                      >
                        {t('retryRelease')}
                      </button>
                    )}
                  </div>
                </div>
              )}

              {!isBusy && error && (
                <button
                  onClick={safeClose}
                  className="ml-auto flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium text-gray-600 bg-gray-100 hover:bg-gray-200 rounded-lg transition-colors"
                >
                  {t('laterAction')}
                </button>
              )}
            </div>
          </div>
        </div>
      </>
    ) : (
      <NoticeCard
        title={info?.has_update ? t('newVersionTitle') : modalTitle}
        subtitle={latestDisplayVersion ? formatUpdateVersion(latestDisplayVersion) : undefined}
        icon={ArrowUpCircle}
        closeLabel={t('laterAction')}
        onClose={safeClose}
      >
          <div className="px-4 py-4">
            {info?.has_update ? (
              <div className="rounded-xl border border-amber-100 bg-amber-50/70 px-3 py-2 text-xs text-amber-800">
                <div className="font-medium">
                  {t('confirmUpgrade', { version: formatUpdateVersion(latestDisplayVersion) })}
                </div>
                <div className="mt-1 leading-5">
                  {enterpriseShown && enterprise ? t('enterpriseDesc', { root: enterprise.installRoot }) : t('newVersionDesc')}
                </div>
              </div>
            ) : (
              <div className="rounded-xl border border-gray-100 bg-gray-50 px-3 py-2 text-xs text-gray-600">
                {checking
                  ? t('checkUpdate')
                  : error ?? (info?.deploy_mode === 'offline' && !info.latest_version ? t('offlineNotChecked') : t('upToDate'))}
                {enterpriseShown && error && !checking && (
                  <a href={ENTERPRISE_UPGRADE_PAGE} className="mt-1 block font-medium text-gray-700 underline">
                    {t('enterpriseOpenPage')}
                  </a>
                )}
              </div>
            )}
            {/* The deploy-mode notice does not depend on has_update: an offline package
                deployment usually cannot reach the update server at all, and the answer to
                "how do I upgrade" is the .run either way. */}
            {info?.update_allowed === false && info.deploy_mode === 'managed' && (
              // Managed install: its supervisor owns package upgrades, so the
              // Docker guidance would be misleading.
              <div className="mt-2 rounded-xl border border-blue-200 bg-blue-50 px-3 py-2.5 text-xs text-blue-700">
                <div className="flex items-center gap-1.5 font-medium">
                  <ShieldCheck className="w-4 h-4 flex-shrink-0" />
                  {t('managedModeTitle')}
                </div>
                <p className="mt-1">{t('managedModeDesc')}</p>
              </div>
            )}
            {info?.update_allowed === false && info.deploy_mode !== 'managed' && (
              <div className="mt-2 rounded-xl border border-blue-200 bg-blue-50 px-3 py-2.5 text-xs text-blue-800">
                <div className="flex items-center gap-1.5 font-medium">
                  {info.deploy_mode === 'offline' ? (
                    <HardDrive className="w-3.5 h-3.5 flex-shrink-0" />
                  ) : (
                    <Container className="w-3.5 h-3.5 flex-shrink-0" />
                  )}
                  {t(info.deploy_mode === 'offline' ? 'offlineModeTitle' : 'dockerModeTitle')}
                </div>
                <p className="mt-1 leading-5">
                  {t(info.deploy_mode === 'offline' ? 'offlineModeDesc' : 'dockerModeDesc')}
                </p>
                <code className="mt-1.5 block rounded bg-blue-100 px-2 py-1 text-xs text-blue-900 select-all">
                  {t(info.deploy_mode === 'offline' ? 'offlineUpgradeHint' : 'dockerUpgradeHint')}
                </code>
              </div>
            )}
          </div>

          <div className="px-4 pb-3 space-y-3">
            <div className="flex items-center justify-between text-xs">
              <span className="text-gray-400">{t('currentVersion')}</span>
              <span className="font-medium text-gray-700">{formatUpdateVersion(currentDisplayVersion)}</span>
            </div>
            <div className="flex items-center justify-between text-xs">
              <span className="text-gray-400">{t('latestVersion')}</span>
              <div className="flex items-center gap-1.5">
                {checking ? (
                  <Loader2 className="w-3 h-3 text-gray-400 animate-spin" />
                ) : latestDisplayVersion ? (
                  <>
                    <span className="font-medium text-gray-700">{formatUpdateVersion(latestDisplayVersion)}</span>
                    {info?.has_update ? (
                      <span className="px-1.5 py-0.5 rounded text-xs font-medium bg-amber-100 text-amber-700">{t('hasUpdate')}</span>
                    ) : (
                      <span className="px-1.5 py-0.5 rounded text-xs font-medium bg-green-100 text-green-700">{t('upToDate')}</span>
                    )}
                  </>
                ) : (
                  <span className="text-gray-400">—</span>
                )}
              </div>
            </div>
          </div>

          <div className="flex items-center gap-2 px-4 pb-4">
            <button
              onClick={() => void fetchVersion(true)}
              disabled={checking}
              className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium text-gray-600 bg-gray-100 hover:bg-gray-200 rounded-lg disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${checking ? 'animate-spin' : ''}`} />
              {t('checkUpdate')}
            </button>

            <button
              onClick={safeClose}
              className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium text-gray-600 bg-gray-100 hover:bg-gray-200 rounded-lg transition-colors"
            >
              {t('laterAction')}
            </button>

            {info?.has_update && onDismiss && (
              <button
                onClick={() => {
                  const dismissalKey = buildUpdateDismissalKey(info);
                  if (dismissalKey) {
                    localStorage.setItem(UPDATE_DISMISSED_KEY, dismissalKey);
                  }
                  onDismiss();
                }}
                className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium text-gray-400 hover:text-gray-600 transition-colors"
                title={t('dismissAction')}
              >
                <BellOff className="w-3.5 h-3.5" />
                {t('dismissAction')}
              </button>
            )}

            {canUpgrade && info?.has_update && info.update_allowed !== false && (
              <NoticePrimaryAction onClick={() => void handleUpgrade()} className="ml-auto">
                <ArrowUpCircle className="w-3.5 h-3.5" />
                {enterpriseShown && !enterprise?.canStart ? t('enterpriseOpenPage') : t('confirmAction')}
              </NoticePrimaryAction>
            )}
          </div>
      </NoticeCard>
    ),
    document.body,
  );
}
