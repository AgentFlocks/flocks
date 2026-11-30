import type { DragEvent, KeyboardEvent, ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { ExternalLink, FolderInput, Loader2, Pencil, Trash2 } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import type { HubSceneSuite } from '@/api/hub';
import EnabledSwitch from '@/components/plugin-groups/EnabledSwitch';
import ExtensionSlot from '@/components/extensions/ExtensionSlot';
import {
  canOpenDetail,
  cardIcons,
  displayDescription,
  displayName,
  isComingSoon,
  isCustom,
  isInstalled,
  isUpdatable,
  primaryAction,
  statusBadges,
  type BadgeTone,
  type PrimaryAction,
  type RunningOperation,
} from '../model';
import { SceneIcon } from '../sceneIcons';

export const BADGE_TONE: Record<BadgeTone, string> = {
  green: 'border-green-200 bg-green-50 text-green-700',
  amber: 'border-amber-200 bg-amber-50 text-amber-700',
  gray: 'border-gray-200 bg-white text-gray-500',
  red: 'border-red-200 bg-red-50 text-red-600',
  blue: 'border-sky-200 bg-sky-50 text-sky-700',
};

export interface SceneItemHandlers {
  onOpen: (suite: HubSceneSuite, tab?: 'detail' | 'workbench' | 'versions') => void;
  onPrimary: (action: PrimaryAction, suite: HubSceneSuite) => void;
  onToggle: (suite: HubSceneSuite) => void;
  onUninstall: (suite: HubSceneSuite) => void;
  /** 删除 of a custom scene that is not installed (an installed one is deleted from 卸载's dialog). */
  onDelete: (suite: HubSceneSuite) => void;
  onGroup: (suite: HubSceneSuite) => void;
}

export function SourceBadge({ suite }: { suite: HubSceneSuite }) {
  const { t } = useTranslation('sceneSuites');
  return (
    <span className="inline-flex items-center gap-1">
      <span className={`rounded px-1.5 py-0.5 text-[11px] font-medium ${isCustom(suite) ? 'bg-emerald-50 text-emerald-700' : 'bg-blue-50 text-blue-700'}`}>
        {isCustom(suite) ? t('badge.custom') : t('badge.builtin')}
      </span>
      {suite.visibility === 'private' && (
        <span className="rounded bg-gray-100 px-1.5 py-0.5 text-[11px] text-gray-500">{t('badge.private')}</span>
      )}
    </span>
  );
}

export function StatusBadges({ suite, running }: { suite: HubSceneSuite; running: RunningOperation | null }) {
  const { t } = useTranslation('sceneSuites');
  return (
    <span className="flex flex-wrap justify-end gap-1">
      {statusBadges(suite, running).map((badge) => (
        <span key={badge.key} className={`whitespace-nowrap rounded border px-1.5 py-0.5 text-[11px] font-medium ${BADGE_TONE[badge.tone]}`}>
          {t(`badge.${badge.key}`)}
        </span>
      ))}
      <ExtensionSlot name="sceneSuites.badges" context={{ suite }} />
    </span>
  );
}

export function CompositionAndVersion({ suite, onVersion }: { suite: HubSceneSuite; onVersion?: () => void }) {
  const { t } = useTranslation('sceneSuites');
  const soon = isComingSoon(suite);
  const version = isInstalled(suite) ? suite.installedVersion || suite.version : suite.version;
  return (
    <div className="space-y-1.5 text-xs text-gray-500">
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="text-gray-400">{t('card.composition')}</span>
        {soon || !(suite.composition?.length) ? (
          <span className="text-gray-600">{t('card.pendingComposition')}</span>
        ) : suite.composition.map((kind) => (
          <span key={kind} className="rounded bg-gray-100 px-1.5 py-0.5 text-[11px] text-gray-600">{kind}</span>
        ))}
      </div>
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="text-gray-400">{t('card.version')}</span>
        <span className="font-medium text-gray-800">{soon ? t('card.pendingVersion') : `v${version}`}</span>
        {isUpdatable(suite) && (
          <>
            <span className="text-gray-400">·</span>
            <span>{t('card.updatableTo')}</span>
            <button
              type="button"
              onClick={(event) => { event.stopPropagation(); onVersion?.(); }}
              className="font-medium text-red-600 underline-offset-2 hover:underline"
            >
              v{suite.version}
            </button>
          </>
        )}
      </div>
    </div>
  );
}

export function PrimaryButton({ suite, action, onPrimary }: {
  suite: HubSceneSuite;
  action: PrimaryAction;
  onPrimary: (action: PrimaryAction, suite: HubSceneSuite) => void;
}) {
  const { t } = useTranslation('sceneSuites');
  if (action === 'none') return null;
  if (action === 'applyPro' || action === 'applyLicence' || action === 'locked') {
    // Where to get the edition or the suite's licence is the extension's to say.
    return (
      <ExtensionSlot name="sceneSuites.lockedAction" context={{ suiteId: suite.id, reason: suite.lockReason ?? null, suite }}>
        {action !== 'locked' && (
          <button type="button" disabled className="rounded-lg bg-gray-900 px-3 py-1.5 text-xs font-semibold text-white opacity-50">
            {action === 'applyPro' ? t('actions.applyPro') : t('actions.applyLicence')}
          </button>
        )}
      </ExtensionSlot>
    );
  }
  const label = action === 'viewProgress' ? t('actions.viewProgress')
    : action === 'install' ? t('actions.install')
      : action === 'completeInstall' ? t('actions.completeInstall')
        : t('actions.configure');
  const quiet = action === 'viewProgress';
  return (
    <button
      type="button"
      disabled={(action === 'install' || action === 'completeInstall' || action === 'configure') && !suite.canMaintain}
      title={!suite.canMaintain && !quiet ? t('actions.needsMaintainer') : undefined}
      onClick={(event) => { event.stopPropagation(); onPrimary(action, suite); }}
      className={quiet
        ? 'inline-flex items-center gap-1 rounded-lg border border-gray-200 bg-white px-3 py-1.5 text-xs font-semibold text-gray-700 hover:bg-gray-50'
        : 'rounded-lg bg-gray-900 px-3 py-1.5 text-xs font-semibold text-white hover:bg-gray-800 disabled:cursor-not-allowed disabled:opacity-50'}
    >
      {quiet && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />}
      {label}
    </button>
  );
}

export function IconAction({ label, disabled, onClick, children }: {
  label: string;
  disabled?: boolean;
  onClick: () => void;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      aria-label={label}
      title={label}
      disabled={disabled}
      onClick={(event) => { event.stopPropagation(); onClick(); }}
      className="rounded-md p-1.5 text-gray-400 transition-colors hover:bg-gray-100 hover:text-gray-700 disabled:cursor-not-allowed disabled:opacity-40"
    >
      {children}
    </button>
  );
}

/**
 * Opens the scene in a browser tab of its own (utils/standaloneScene): the main button of a scene
 * that opens, in the place of the other main buttons (安装, 配置), saying what it does. A link, so
 * the browser's own ways to open one work as well; a click on it is not one on the card or row
 * around it.
 */
export function OpenInTabAction({ href, name }: { href: string; name: string }) {
  const { t } = useTranslation('sceneSuites');
  // Names the scene for a screen reader, and starts with the words on the button.
  const label = t('actions.openStandalone', { name });
  return (
    <Link
      to={href}
      target="_blank"
      rel="noopener noreferrer"
      aria-label={label}
      title={label}
      // Dragged, the card moves to a group, as from its other actions.
      draggable={false}
      data-scene-standalone
      onClick={(event) => event.stopPropagation()}
      // Inverted in the dark theme (as LicenceUi's main button): a dark fill there would be the card's own.
      className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg bg-zinc-950 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-zinc-800 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-red-500 focus-visible:ring-offset-1 dark:bg-zinc-100 dark:text-zinc-950 dark:hover:bg-zinc-200"
    >
      <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
      {t('actions.openInNewTab')}
    </Link>
  );
}

export function SceneSwitch({ suite, running, busy, onToggle }: {
  suite: HubSceneSuite;
  running: RunningOperation | null;
  busy: boolean;
  onToggle: (suite: HubSceneSuite) => void;
}) {
  const { t } = useTranslation('sceneSuites');
  if (isComingSoon(suite) || suite.locked) return <span />;
  const installed = isInstalled(suite);
  const enabled = installed && suite.enabled !== false;
  const reason = !installed ? t('actions.installFirst')
    : running?.status === 'running' ? t('actions.busy')
      : !suite.canMaintain ? t('actions.needsMaintainer')
        : undefined;
  return (
    <EnabledSwitch
      enabled={enabled}
      loading={busy}
      label={installed ? (enabled ? t('actions.enable') : t('actions.disable')) : ''}
      title={enabled ? t('actions.disableScene') : t('actions.enableScene')}
      disabledReason={reason}
      onChange={() => onToggle(suite)}
    />
  );
}

export default function SceneCard({ suite, running, busy, zh, handlers, openInTabHref, draggable, onDragStart }: {
  suite: HubSceneSuite;
  running: RunningOperation | null;
  busy: boolean;
  zh: boolean;
  handlers: SceneItemHandlers;
  /** Where the scene opens in a browser tab of its own; none while it cannot open. */
  openInTabHref?: string;
  draggable?: boolean;
  onDragStart?: (event: DragEvent, suite: HubSceneSuite) => void;
}) {
  const { t } = useTranslation('sceneSuites');
  const soon = isComingSoon(suite);
  const opens = canOpenDetail(suite);
  const action = primaryAction(suite, running);
  const icons = cardIcons(suite, running);
  const operationRunning = running?.status === 'running';
  const name = displayName(suite, zh);

  const open = () => { if (opens) handlers.onOpen(suite); };
  const onKeyDown = (event: KeyboardEvent) => {
    if (!opens) return;
    // Enter and Space on a button inside the card (uninstall, the switch…) are that button's.
    if ((event.key === 'Enter' || event.key === ' ') && event.target === event.currentTarget) {
      event.preventDefault();
      open();
    }
    if (event.altKey && (event.key === 'm' || event.key === 'M') && icons.group) {
      event.preventDefault();
      handlers.onGroup(suite);
    }
  };

  return (
    <article
      data-suite-id={suite.id}
      aria-label={soon ? `${name}，${t('badge.comingSoon')}` : opens ? name : `${name}，${t('card.detailLocked')}`}
      tabIndex={opens ? 0 : -1}
      role={opens ? 'button' : 'group'}
      draggable={draggable && !soon}
      onDragStart={(event) => onDragStart?.(event, suite)}
      onClick={open}
      onKeyDown={onKeyDown}
      className={`flex flex-col rounded-xl border border-gray-200 bg-white transition-shadow ${opens ? 'cursor-pointer hover:shadow-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-red-500' : ''}`}
    >
      <div className="flex-1 space-y-3 p-4">
        <div className="flex items-start justify-between gap-3">
          <div className="flex min-w-0 items-start gap-3">
            <SceneIcon suite={suite} />
            <div className="min-w-0">
              <h3 className="truncate text-sm font-semibold text-gray-900">{name}</h3>
              <div className="mt-1"><SourceBadge suite={suite} /></div>
            </div>
          </div>
          <StatusBadges suite={suite} running={running} />
        </div>
        <p className="line-clamp-2 text-xs leading-5 text-gray-500" title={displayDescription(suite, zh)}>
          {displayDescription(suite, zh)}
        </p>
        <CompositionAndVersion suite={suite} onVersion={() => handlers.onOpen(suite, 'versions')} />
        <ExtensionSlot name="sceneSuites.notice" context={{ suite, awaitingLaunch: soon }} />
      </div>
      {!soon && (
        // Wraps on a narrow card (a phone, English words): the buttons keep their words and stay on the card.
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-gray-100 px-4 py-2.5">
          <SceneSwitch suite={suite} running={running} busy={busy} onToggle={handlers.onToggle} />
          <div className="ml-auto flex flex-wrap items-center justify-end gap-1">
            {icons.uninstall && (
              <IconAction
                label={t('actions.uninstall')}
                disabled={operationRunning || !suite.canMaintain}
                onClick={() => handlers.onUninstall(suite)}
              >
                <Trash2 className="h-4 w-4" aria-hidden="true" />
              </IconAction>
            )}
            {icons.remove && (
              <IconAction
                label={t('actions.delete')}
                disabled={operationRunning || !suite.canMaintain}
                onClick={() => handlers.onDelete(suite)}
              >
                <Trash2 className="h-4 w-4" aria-hidden="true" />
              </IconAction>
            )}
            {icons.group && (
              <IconAction label={t('actions.group')} onClick={() => handlers.onGroup(suite)}>
                <FolderInput className="h-4 w-4" aria-hidden="true" />
              </IconAction>
            )}
            {icons.edit && (
              <IconAction
                label={t('actions.editConfig')}
                disabled={!suite.canMaintain}
                onClick={() => handlers.onOpen(suite, 'workbench')}
              >
                <Pencil className="h-4 w-4" aria-hidden="true" />
              </IconAction>
            )}
            <PrimaryButton suite={suite} action={action} onPrimary={handlers.onPrimary} />
            {openInTabHref && <OpenInTabAction href={openInTabHref} name={name} />}
          </div>
        </div>
      )}
    </article>
  );
}
