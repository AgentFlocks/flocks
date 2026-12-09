import { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import { Loader2, ShieldCheck } from 'lucide-react';
import PageHeader from '@/components/common/PageHeader';
import { useToast } from '@/components/common/Toast';
import { NEUTRAL_SQUARE, PILL, SQUARE, TONE, levelLabel } from '@/components/pluginAccess/AccessBadges';
import PluginDrawer from '@/components/pluginAccess/PluginDrawer';
import { decideRequest } from '@/components/pluginAccess/decideRequest';
import {
  REQUEST_KIND_TONE,
  REQUEST_STATUS_TONE,
  opensToEveryone,
  requestKindLabel,
  requestStatusLabel,
  requestTime,
} from '@/components/pluginAccess/requestText';
import { BTN_XS, BTN_XS_PRIMARY, INPUT } from '@/components/pluginAccess/styles';
import {
  pluginAccessAPI,
  type AccessRequest,
  type ColleagueAccount,
  type Grant,
  type ShareTarget,
} from '@/api/pluginAccess';
import { PLUGIN_ACCESS_CHANGED_EVENT, notifyPluginAccessChanged, usePluginAccessStatus } from '@/hooks/usePluginAccessStatus';
import { extractErrorMessage } from '@/utils/error';
import { formatSmartTime } from '@/utils/time';

/**
 * 设置 → 权限审批 (the v0.5 prototype's renderApprovalsPage): one 审批清单 for
 * shares with everyone, requests to use a plugin and ownership transfers,
 * pending ones first, decided in the row; the bell shows the same to-dos.
 */
export default function PluginAccessPanel() {
  const { t, ready } = useTranslation('pluginAccess', { useSuspense: false });
  const status = usePluginAccessStatus();

  if (!ready || !status) {
    return <div className="flex h-40 items-center justify-center"><Loader2 className="h-5 w-5 animate-spin text-gray-400" /></div>;
  }

  return (
    <div data-testid="plugin-access-panel">
      <PageHeader title={t('panel.title')} description={t('panel.description')} icon={<ShieldCheck className="h-8 w-8" />} />
      <ApprovalList t={t} pending={status.pending} />
    </div>
  );
}

/** Group and colleague names, to say whom a share would open a plugin to. */
function useNames() {
  const [groups, setGroups] = useState<ShareTarget[]>([]);
  const [users, setUsers] = useState<ColleagueAccount[]>([]);
  useEffect(() => {
    pluginAccessAPI.shareTargets().then((res) => setGroups(res.data)).catch(() => setGroups([]));
    pluginAccessAPI.users().then((res) => setUsers(res.data)).catch(() => setUsers([]));
  }, []);
  return { groups, users };
}

function grantsText(t: TFunction, grants: Grant[], names: ReturnType<typeof useNames>): string {
  return grants.filter((grant) => grant.level !== 'deny').map((grant) => {
    const who = grant.subject.kind === 'all'
      ? t('scope.all')
      : grant.subject.kind === 'role'
        ? t(`roles.${grant.subject.id}`, { defaultValue: grant.subject.id })
        : grant.subject.kind === 'group'
          ? names.groups.find((group) => group.id === grant.subject.id)?.name ?? grant.subject.id
          : names.users.find((user) => user.id === grant.subject.id)?.name ?? grant.subject.id;
    return `${who} · ${levelLabel(t, grant.level)}`;
  }).join('、');
}

type StatusFilter = 'all' | 'pending' | 'done';

function ApprovalList({ t, pending }: { t: TFunction; pending: number }) {
  const { i18n } = useTranslation();
  const toast = useToast();
  const names = useNames();
  const [filter, setFilter] = useState<StatusFilter>('all');
  const [items, setItems] = useState<AccessRequest[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [opened, setOpened] = useState<AccessRequest | null>(null);

  // Every request this user sees (the server puts the pending ones first); the filter only narrows the table.
  const load = useCallback(async () => {
    try {
      const res = await pluginAccessAPI.requests();
      setItems(res.data);
      setError(null);
    } catch (err) {
      setItems((current) => current ?? []);
      setError(extractErrorMessage(err));
    }
  }, []);

  // In step with the bell: a decision made there, or a new request the status poll counted, reloads the list.
  useEffect(() => {
    void load();
  }, [load, pending]);
  useEffect(() => {
    const onChange = () => { void load(); };
    window.addEventListener(PLUGIN_ACCESS_CHANGED_EVENT, onChange);
    return () => window.removeEventListener(PLUGIN_ACCESS_CHANGED_EVENT, onChange);
  }, [load]);

  const decide = async (request: AccessRequest, approve: boolean) => {
    setBusy(`${request.id}:${approve ? 'approve' : 'reject'}`);
    await decideRequest(t, toast, request, approve);
    setBusy(null);
  };

  // The requester takes back a request nobody has decided yet (a transfer sent to the wrong colleague too).
  const withdraw = async (request: AccessRequest) => {
    setBusy(`${request.id}:cancel`);
    try {
      await pluginAccessAPI.cancel(request.id);
      toast.success(t('requests.done.cancel'));
    } catch (err) {
      toast.error(t('requests.failed'), extractErrorMessage(err));
    }
    notifyPluginAccessChanged();
    setBusy(null);
  };

  const all = items ?? [];
  const pendingCount = all.filter((request) => request.status === 'pending').length;
  const rows = all.filter((request) => filter === 'all' || (filter === 'pending') === (request.status === 'pending'));
  // As the prototype: the requester, and for a transfer whom it goes to. A share with
  // everyone says so in its kind; one with groups or colleagues names them here.
  const who = (request: AccessRequest) => {
    if (request.kind === 'transfer') return `${request.requester_name} → ${request.target_user_name || request.target_user_id}`;
    if (request.kind === 'share' && !opensToEveryone(request)) {
      const to = grantsText(t, request.proposed_grants, names);
      return to ? `${request.requester_name} → ${to}` : request.requester_name;
    }
    return request.requester_name;
  };
  const note = (request: AccessRequest) => {
    const shares = request.kind === 'transfer' && request.sharesKept !== undefined ? t('requests.sharesKept', { count: request.sharesKept }) : '';
    return `${request.note}${shares}`;
  };
  const waiting = (request: AccessRequest) => {
    if (request.status !== 'pending') return t('requests.closed');
    if (request.kind === 'transfer') return t('requests.waitingFor', { name: request.target_user_name || request.target_user_id });
    return t('requests.waiting');
  };
  // .data-table: th 10px 14px on the subtle row, td 12px 14px; on a phone each row is a card.
  const head = 'whitespace-nowrap px-3.5 py-2.5 text-left text-xs font-medium text-gray-500';
  const cell = 'px-3.5 py-3 align-middle max-md:block max-md:px-0 max-md:py-1';

  return (
    <div className="mb-3.5 rounded-xl border border-gray-200 bg-white px-5 py-[18px] max-md:px-3.5 max-md:py-3.5">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="text-[15.5px] font-semibold text-gray-900">{t('requests.title')}</h3>
          {items !== null && <span className={`${SQUARE} ${NEUTRAL_SQUARE}`}>{t('requests.total', { count: all.length })}</span>}
          {pendingCount > 0 && <span className={`${PILL} ${TONE.amber}`}>{t('requests.pendingCount', { count: pendingCount })}</span>}
        </div>
        <select
          aria-label={t('requests.filterLabel')}
          value={filter}
          onChange={(event) => setFilter(event.target.value as StatusFilter)}
          className={INPUT}
        >
          <option value="all">{t('requests.filter.all', { count: all.length })}</option>
          <option value="pending">{t('requests.filter.pending', { count: pendingCount })}</option>
          <option value="done">{t('requests.filter.done', { count: all.length - pendingCount })}</option>
        </select>
      </div>
      {error && <p className="mb-3 text-sm text-red-600" role="alert">{error}</p>}
      {items === null ? (
        <div className="flex h-32 items-center justify-center"><Loader2 className="h-5 w-5 animate-spin text-gray-400" /></div>
      ) : (
        <div className="overflow-hidden rounded-xl border border-gray-200 bg-white shadow-sm">
          <table className="w-full border-collapse text-[13.5px] max-md:block" data-testid="access-requests">
            <thead className="border-b border-gray-200 bg-gray-50 max-md:hidden">
              <tr>
                <th className={head}>{t('requests.columns.plugin')}</th>
                <th className={head} style={{ width: 118 }}>{t('requests.columns.kind')}</th>
                <th className={head} style={{ width: 130 }}>{t('requests.columns.who')}</th>
                <th className={head}>{t('requests.columns.note')}</th>
                <th className={head} style={{ width: 94 }}>{t('requests.columns.status')}</th>
                <th className={head} style={{ width: 96 }}>{t('requests.columns.time')}</th>
                <th className={`${head} text-right`} style={{ width: 146 }}>{t('requests.columns.actions')}</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-200 max-md:block">
              {rows.length === 0 && (
                <tr className="max-md:block">
                  <td colSpan={7} className="px-7 py-7 text-center text-sm text-gray-400 max-md:block">{t('requests.empty')}</td>
                </tr>
              )}
              {rows.map((request) => (
                <tr key={request.id} className="transition-colors hover:bg-gray-50 max-md:block max-md:px-3.5 max-md:py-3">
                  <td className={cell}>
                    <button
                      type="button"
                      title={t(`types.${request.type}`, { defaultValue: request.type })}
                      className="text-left text-sm font-medium text-gray-900 [overflow-wrap:anywhere] hover:text-red-600 hover:underline"
                      onClick={() => setOpened(request)}
                    >
                      {request.plugin_name || request.plugin_id}
                    </button>
                  </td>
                  <td className={cell}>
                    <span className={`${PILL} ${REQUEST_KIND_TONE[request.kind]}`}>{requestKindLabel(t, request)}</span>
                  </td>
                  <td className={`${cell} text-[13px] text-gray-900 [overflow-wrap:anywhere]`}>{who(request)}</td>
                  <td className={`${cell} text-[12.5px] text-gray-600`}>
                    <p className="whitespace-pre-wrap [overflow-wrap:anywhere]">{note(request)}</p>
                  </td>
                  <td className={cell}>
                    <span className={`${PILL} ${REQUEST_STATUS_TONE[request.status]}`}>{requestStatusLabel(t, request)}</span>
                  </td>
                  <td className={`${cell} whitespace-nowrap text-xs text-gray-400`} title={formatSmartTime(request.created_at, i18n.language)}>
                    {requestTime(request.created_at, i18n.language)}
                  </td>
                  <td className={`${cell} text-right`}>
                    {request.canDecide ? (
                      <div className="inline-flex items-center gap-1.5 max-md:mt-1 max-md:flex-wrap">
                        <button type="button" className={BTN_XS} disabled={busy !== null} onClick={() => void decide(request, false)}>
                          {busy === `${request.id}:reject` && <Loader2 className="h-3 w-3 animate-spin" />}
                          {t(request.kind === 'transfer' ? 'requests.refuse' : 'requests.reject')}
                        </button>
                        <button type="button" className={BTN_XS_PRIMARY} disabled={busy !== null} onClick={() => void decide(request, true)}>
                          {busy === `${request.id}:approve` && <Loader2 className="h-3 w-3 animate-spin" />}
                          {t(request.kind === 'transfer' ? 'requests.accept' : 'requests.approve')}
                        </button>
                      </div>
                    ) : request.canCancel ? (
                      <div className="inline-flex items-center gap-1.5 max-md:mt-1 max-md:flex-wrap">
                        <span className="text-xs text-gray-400">{waiting(request)}</span>
                        <button type="button" className={BTN_XS} disabled={busy !== null} onClick={() => void withdraw(request)}>
                          {busy === `${request.id}:cancel` && <Loader2 className="h-3 w-3 animate-spin" />}
                          {t('requests.cancel')}
                        </button>
                      </div>
                    ) : (
                      <span className="text-xs text-gray-400">{waiting(request)}</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {/* The prototype opens the plugin's drawer on its 访问授权 tab from the name. */}
      {opened && (
        <PluginDrawer
          key={`${opened.type}:${opened.plugin_id}`}
          target={{ type: opened.type, id: opened.plugin_id, name: opened.plugin_name || opened.plugin_id }}
          initialTab="access"
          onClose={() => setOpened(null)}
          onChanged={() => void load()}
        />
      )}
    </div>
  );
}
