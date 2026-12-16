import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { Blocks, KeyRound, Play, Share2 } from 'lucide-react';
import type { HubPluginType } from '@/api/hub';
import { pluginAccessAPI, type AccessSummary } from '@/api/pluginAccess';
import { useToast } from '@/components/common/Toast';
import { PLUGIN_ACCESS_CHANGED_EVENT, usePluginAccessStatus } from '@/hooks/usePluginAccessStatus';
import { extractErrorMessage } from '@/utils/error';
import { LevelBadge, NEUTRAL_PILL, OwnershipBadge, PILL, ScopeBadge } from './AccessBadges';
import PluginDrawer from './PluginDrawer';
import RequestUseDialog from './RequestUseDialog';
import { startPluginUse } from './startUse';
import { BTN_XS } from './styles';

interface SummariesContext {
  type: string;
  items: Record<string, AccessSummary>;
  admin: boolean;
  open: (target: { id: string; name: string }) => void;
  request: (target: { id: string; name: string }) => void;
}

const Context = createContext<SummariesContext | null>(null);

/**
 * A capability page's plugins (skills, agents, workflows) and what the user
 * may do with each, read in one request while the plugin rules are on.  The
 * chips and read-only checks below read from it; without the rules (or this
 * provider) they render nothing and change nothing.
 */
export function PluginAccessSummaries({ type, ids, children }: { type: string; ids: string[]; children: ReactNode }) {
  const status = usePluginAccessStatus();
  const on = Boolean(status?.enabled);
  const [items, setItems] = useState<Record<string, AccessSummary>>({});
  const [target, setTarget] = useState<{ id: string; name: string } | null>(null);
  const [asking, setAsking] = useState<{ id: string; name: string } | null>(null);
  const admin = Boolean(status?.isAdmin);
  // One request per distinct set of plugins, not per render.
  const idsKey = on ? Array.from(new Set(ids)).sort().join('\n') : '';

  useEffect(() => {
    if (!idsKey) {
      setItems({});
      return undefined;
    }
    let cancelled = false;
    // Only the latest answer counts: an earlier reload may come back after a later one.
    let asked = 0;
    let askedAt = 0;
    let answered = false;
    const wanted = idsKey.split('\n');
    const load = () => {
      const mine = ++asked;
      askedAt = Date.now();
      pluginAccessAPI.summaries(type, wanted)
        .then((res) => {
          if (cancelled || mine !== asked) return;
          answered = true;
          setItems(res.data.enabled ? res.data.items : {});
        })
        // A reload that fails keeps what the cards last said (and what they keep read-only).
        .catch(() => { if (!cancelled && mine === asked && !answered) setItems({}); });
    };
    // Back on the page (from another tab or window, as the page's own list reloads): an admin
    // may have decided a request meanwhile, and the cards say what the user may do now.
    const onReturn = () => { if (Date.now() - askedAt >= 1000) load(); };
    const onVisible = () => { if (document.visibilityState === 'visible') onReturn(); };
    load();
    window.addEventListener(PLUGIN_ACCESS_CHANGED_EVENT, load);
    window.addEventListener('focus', onReturn);
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      cancelled = true;
      window.removeEventListener(PLUGIN_ACCESS_CHANGED_EVENT, load);
      window.removeEventListener('focus', onReturn);
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, [idsKey, type]);

  const value = useMemo(() => ({ type, items, admin, open: setTarget, request: setAsking }), [admin, items, type]);
  return (
    <Context.Provider value={value}>
      {children}
      {/* The prototype's plugin drawer, on its 访问授权 / 共享与所有权 tab. */}
      {target && (
        <PluginDrawer
          key={target.id}
          target={{ type: type as HubPluginType, id: target.id, name: target.name }}
          initialTab="access"
          onClose={() => setTarget(null)}
        />
      )}
      {/* 申请使用 (a member who may only see it); sending it reloads the cards. */}
      {asking && (
        <RequestUseDialog type={type} id={asking.id} name={asking.name} onClose={() => setAsking(null)} onSent={() => setAsking(null)} />
      )}
    </Context.Provider>
  );
}

/** One plugin's access on a capability page (undefined: the rules are off or it was not asked). */
export function usePluginAccessSummary(id: string | null | undefined): AccessSummary | undefined {
  const context = useContext(Context);
  return id ? context?.items[id] : undefined;
}

/** Why the user may not change this plugin, or undefined when they may (or the rules are off). */
export function usePluginEditBlock(id: string | null | undefined): string | undefined {
  const summary = usePluginAccessSummary(id);
  const { t, ready } = useTranslation('pluginAccess', { useSuspense: false });
  if (!summary || summary.canEdit) return undefined;
  return ready ? t('chip.noEdit') : 'Read only';
}

/** The level a card's plugin gives this user, after 官方 / 个人 (the prototype's asset-card badges). */
export function PluginAccessTags({ id }: { id: string }) {
  const summary = usePluginAccessSummary(id);
  const { t, ready } = useTranslation('pluginAccess', { useSuspense: false });
  if (!summary || !ready) return null;
  return (
    <>
      <OwnershipBadge t={t} summary={summary} />
      <LevelBadge t={t} level={summary.level} />
    </>
  );
}

/**
 * The prototype's asset-card foot (renderAssetPage): who may use the plugin
 * (managers: the first two grants, 仅自己可见 for a personal plugin shared with
 * nobody) and its buttons: 共享 / 授权 for whoever manages it, 去使用 for whoever
 * may use it, 申请使用 for a member who may only see it. Unlike the hub's rows
 * (PluginRowActions) an admin also gets 去使用 here, as in the prototype.
 */
export function PluginAccessFoot({ id, name, className = '', compact = false }: {
  id: string;
  name: string;
  className?: string;
  /** A list row's 操作 cell: the buttons only, 共享 / 授权 and 去使用 as icons. */
  compact?: boolean;
}) {
  const context = useContext(Context);
  const summary = id ? context?.items[id] : undefined;
  // Nothing to add while the rules are off: the page may be drawn without a router then (its tests).
  if (!context || !summary) return null;
  return <AccessFoot context={context} summary={summary} id={id} name={name} className={className} compact={compact} />;
}

const ICON_BUTTON = 'inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-gray-200 text-gray-500 transition-colors hover:border-slate-300 hover:bg-gray-50 hover:text-slate-700';

function AccessFoot({ context, summary, id, name, className, compact }: {
  context: SummariesContext;
  summary: AccessSummary;
  id: string;
  name: string;
  className: string;
  compact: boolean;
}) {
  const { t, ready } = useTranslation('pluginAccess', { useSuspense: false });
  const navigate = useNavigate();
  const toast = useToast();
  if (!ready) return null;
  const personal = summary.ownership === 'personal';
  const scope = summary.scope;
  const shown = scope?.slice(0, 2) ?? [];
  const more = (scope?.length ?? 0) - shown.length;
  const use = () => {
    startPluginUse({ type: context.type, id, name }, t, navigate)
      .then(() => toast.success(t('use.toast', { name })))
      .catch((error) => toast.error(t('use.failed'), extractErrorMessage(error)));
  };
  const manageLabel = personal ? t('actions.share') : t('actions.grant');
  const request = summary.level === 'view' && !context.admin && (summary.requested
    ? <button type="button" className={BTN_XS} disabled>{t('actions.requested')}</button>
    : <button type="button" className={BTN_XS} onClick={() => context.request({ id, name })}>{t('actions.request')}</button>);
  const usable = summary.level === 'use' || summary.level === 'edit';
  if (compact) {
    return (
      <span className={`inline-flex shrink-0 items-center gap-1 ${className}`} data-testid={`access-foot-${id}`} onClick={(event) => event.stopPropagation()}>
        {summary.canManage && (
          <button type="button" className={ICON_BUTTON} title={manageLabel} aria-label={`${manageLabel} ${name}`} onClick={() => context.open({ id, name })}>
            {personal ? <Share2 className="h-3.5 w-3.5" /> : <KeyRound className="h-3.5 w-3.5" />}
          </button>
        )}
        {usable && (
          <button type="button" className={ICON_BUTTON} title={t('actions.use')} aria-label={`${t('actions.use')} ${name}`} onClick={use}>
            <Play className="h-3.5 w-3.5" />
          </button>
        )}
        {request}
      </span>
    );
  }
  return (
    <div className={`flex min-w-0 flex-wrap items-center gap-2 ${className}`} data-testid={`access-foot-${id}`} onClick={(event) => event.stopPropagation()}>
      {scope && (
        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-[5px]">
          {scope.length === 0 && (
            <span className={`${PILL} ${NEUTRAL_PILL}`}>{personal ? t('scope.selfOnly') : t('scope.notOpened')}</span>
          )}
          {shown.map((item) => <ScopeBadge key={`${item.kind}:${item.id ?? ''}`} t={t} item={item} />)}
          {more > 0 && <span className={`${PILL} ${NEUTRAL_PILL}`}>+{more}</span>}
        </div>
      )}
      <div className="ml-auto inline-flex shrink-0 flex-nowrap items-center gap-1.5">
        {summary.canManage && (
          <button
            type="button"
            className={BTN_XS}
            title={personal ? t('actions.shareTip') : t('actions.grantTip')}
            onClick={() => context.open({ id, name })}
          >
            <Share2 className="h-[13px] w-[13px]" />
            {manageLabel}
          </button>
        )}
        {usable && (
          <button type="button" className={BTN_XS} onClick={use}>
            <Play className="h-[13px] w-[13px]" />
            {t('actions.use')}
          </button>
        )}
        {/* 申请使用 is a member's; an admin sees a colleague's plugin this way only while its share waits for them. */}
        {request}
      </div>
    </div>
  );
}

/**
 * 新建个人技能 / 工作流 / 智能体: a member's create button while the plugin rules are on (undefined: keep
 * the page's own). What a member creates is theirs (requirement 3.3, every capability page).
 */
export function usePersonalCreateLabel(type: 'skill' | 'workflow' | 'agent'): string | undefined {
  const status = usePluginAccessStatus();
  const { t, ready } = useTranslation('pluginAccess', { useSuspense: false });
  if (!status?.enabled || status.isAdmin || !ready) return undefined;
  return t(`assets.newPersonal.${type}`);
}

/** 前往插件广场 beside a capability page's create button (the prototype's asset pages), while the plugin rules are on. */
export function HubLinkButton({ type }: { type: 'skill' | 'workflow' | 'agent' }) {
  const status = usePluginAccessStatus();
  const { t, ready } = useTranslation('pluginAccess', { useSuspense: false });
  if (!status?.enabled || !ready) return null;
  return (
    <Link
      to={`/hub?type=${type}`}
      className="inline-flex items-center gap-1.5 whitespace-nowrap rounded-lg border border-gray-300 bg-white px-3 py-1.5 text-sm text-gray-700 transition-colors hover:bg-gray-50"
    >
      <Blocks className="h-4 w-4" />
      {t('assets.toHub')}
    </Link>
  );
}

/**
 * The prototype's title and description of a capability page (技能库, 智能体, 工作流) while the plugin
 * rules are on: they say a new plugin is the creator's and how it is shared. Undefined: the page's own.
 */
export function useAssetPageHeader(type: 'skill' | 'workflow' | 'agent'): { title: string; description: string } | undefined {
  const status = usePluginAccessStatus();
  const { t, ready } = useTranslation('pluginAccess', { useSuspense: false });
  if (!status?.enabled || !ready) return undefined;
  return { title: t(`assets.header.${type}.title`), description: t(`assets.header.${type}.description`) };
}
