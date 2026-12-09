import { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Loader2 } from 'lucide-react';
import { pluginAccessAPI, type AccessRequest } from '@/api/pluginAccess';
import { useToast } from '@/components/common/Toast';
import { PLUGIN_ACCESS_CHANGED_EVENT } from '@/hooks/usePluginAccessStatus';
import { PILL, TONE } from './AccessBadges';
import { decideRequest } from './decideRequest';
import { REQUEST_KIND_TONE, requestKindLabel, requestTime } from './requestText';
import { BTN_XS, BTN_XS_PRIMARY } from './styles';

/**
 * The bell's to-dos (the v0.5 prototype's 通知与待办): ownership offered to the
 * user first, then the shares and use requests they decide, each decided on
 * its card without leaving the page.
 */
export default function AccessTodoCards() {
  const { t, ready, i18n } = useTranslation('pluginAccess', { useSuspense: false });
  const toast = useToast();
  const [items, setItems] = useState<AccessRequest[] | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const load = useCallback(() => {
    pluginAccessAPI.requests('pending')
      .then((res) => {
        const mine = res.data.filter((request) => request.canDecide);
        setItems([...mine.filter((request) => request.kind === 'transfer'), ...mine.filter((request) => request.kind !== 'transfer')]);
      })
      .catch(() => setItems([]));
  }, []);

  // A decision here or on the approvals page, or a status reload, brings the cards up to date.
  useEffect(() => {
    load();
    window.addEventListener(PLUGIN_ACCESS_CHANGED_EVENT, load);
    return () => window.removeEventListener(PLUGIN_ACCESS_CHANGED_EVENT, load);
  }, [load]);

  if (!ready || items === null) {
    return <div className="flex justify-center py-3"><Loader2 className="h-4 w-4 animate-spin text-ui-muted" /></div>;
  }
  if (items.length === 0) {
    return <p className="px-3 py-[18px] text-center text-[13px] text-ui-muted" data-testid="access-todo-empty">{t('todo.empty')}</p>;
  }

  const decide = async (request: AccessRequest, approve: boolean) => {
    setBusy(request.id);
    await decideRequest(t, toast, request, approve);
    setBusy(null);
  };

  return (
    <>
      {items.map((request) => {
        const transfer = request.kind === 'transfer';
        const plugin = request.plugin_name || request.plugin_id;
        return (
          <div key={request.id} data-testid="access-todo" className="mx-1 my-1.5 rounded-lg border border-ui-border/70 bg-ui-subtle p-2.5">
            <div className="mb-1 flex items-center justify-between gap-1.5">
              <span className={`${PILL} ${transfer ? TONE.personal : REQUEST_KIND_TONE[request.kind]}`}>
                {transfer ? t('todo.transfer') : requestKindLabel(t, request)}
              </span>
              <span className="shrink-0 text-[11px] text-ui-muted">{requestTime(request.created_at, i18n.language)}</span>
            </div>
            <div className="text-[13px] font-medium text-ui-text [overflow-wrap:anywhere]">
              {transfer
                ? t('todo.transferLine', { from: request.requester_name, plugin })
                : t('todo.requestLine', { name: request.requester_name, plugin })}
            </div>
            <div className="mb-2 mt-[3px] line-clamp-3 text-xs text-ui-secondary [overflow-wrap:anywhere]">{request.note}</div>
            <div className="flex justify-end gap-1.5">
              <button type="button" role="menuitem" className={BTN_XS} disabled={busy !== null} onClick={() => void decide(request, false)}>
                {t(transfer ? 'requests.refuse' : 'requests.reject')}
              </button>
              <button type="button" role="menuitem" className={BTN_XS_PRIMARY} disabled={busy !== null} onClick={() => void decide(request, true)}>
                {busy === request.id && <Loader2 className="h-3 w-3 animate-spin" />}
                {t(transfer ? 'requests.accept' : 'requests.approve')}
              </button>
            </div>
          </div>
        );
      })}
    </>
  );
}
