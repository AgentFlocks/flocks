import type { ReactNode } from 'react';
import type { TFunction } from 'i18next';
import { KeyRound, Play, Share2 } from 'lucide-react';
import type { AccessSummary } from '@/api/pluginAccess';
import { BTN_XS } from './styles';

/**
 * A plugin's buttons as the v0.5 prototype's renderPluginActionButtons lays
 * them out, for the hub's rows and (compact) its detail drawer:
 *
 * - an admin on an official plugin: 授权, then the hub's 安装 / 补全安装 /
 *   更新 / 卸载 (``hubActions``);
 * - the owner of a personal plugin: 共享 and 去使用;
 * - an admin on a colleague's shared plugin: 授权;
 * - a member who may only see it: 申请使用, or 已申请 while it waits;
 * - a member who may use it: 去使用.
 *
 * Compact (the drawer) leaves out 授权 and 共享: the drawer's own tab does that.
 */
export default function PluginRowActions({
  t,
  access,
  admin,
  installed = true,
  compact = false,
  hubActions,
  onOpenAccess,
  onUse,
  onRequest,
}: {
  t: TFunction;
  access: Pick<AccessSummary, 'level' | 'ownership' | 'isOwner' | 'canManage' | 'requested'>;
  admin: boolean;
  /** Not installed yet: nothing to go and use. */
  installed?: boolean;
  compact?: boolean;
  hubActions?: ReactNode;
  onOpenAccess: () => void;
  onUse: () => void;
  onRequest: () => void;
}) {
  const buttons: ReactNode[] = [];
  const personal = access.ownership === 'personal';
  const grant = (title: string) => (
    <button key="grant" type="button" className={BTN_XS} title={title} onClick={onOpenAccess}>
      <KeyRound className="h-[13px] w-[13px]" />
      {t('actions.grant')}
    </button>
  );
  const share = (
    <button key="share" type="button" className={BTN_XS} title={t('actions.shareTip')} onClick={onOpenAccess}>
      <Share2 className="h-[13px] w-[13px]" />
      {t('actions.share')}
    </button>
  );
  const use = installed ? (
    <button key="use" type="button" className={BTN_XS} onClick={onUse}>
      <Play className="h-[13px] w-[13px]" />
      {t('actions.use')}
    </button>
  ) : null;

  if (admin) {
    if (!personal) {
      if (!compact) buttons.push(grant(t('actions.grantTip')));
      if (hubActions) buttons.push(<span key="hub" className="contents">{hubActions}</span>);
    } else if (access.isOwner) {
      if (!compact) buttons.push(share);
      buttons.push(use);
    } else if (!compact) {
      buttons.push(grant(t('actions.grantPersonalTip')));
    }
  } else if (personal && access.isOwner) {
    if (!compact) buttons.push(share);
    buttons.push(use);
  } else if (access.level === 'view') {
    buttons.push(access.requested ? (
      <button key="requested" type="button" className={BTN_XS} disabled>{t('actions.requested')}</button>
    ) : (
      <button key="request" type="button" className={BTN_XS} onClick={onRequest}>{t('actions.request')}</button>
    ));
  } else if (access.level === 'use' || access.level === 'edit') {
    buttons.push(use);
  }

  const shown = buttons.filter(Boolean);
  if (shown.length === 0) return null;
  return <div className="inline-flex flex-nowrap items-center gap-1.5">{shown}</div>;
}
