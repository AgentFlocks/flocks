import { useEffect, useState } from 'react';
import { Trans, useTranslation } from 'react-i18next';
import { Loader2 } from 'lucide-react';
import {
  pluginAccessAPI,
  type GrantLevel,
  type GrantSubject,
  type ScopeItem,
  type UserGroup,
} from '@/api/pluginAccess';
import { useToast } from '@/components/common/Toast';
import { notifyPluginAccessChanged } from '@/hooks/usePluginAccessStatus';
import { extractErrorMessage } from '@/utils/error';
import AccessModal from './AccessModal';
import { BTN, BTN_PRIMARY, FIELD_LABEL, INFO_BANNER_AMBER, INPUT, RADIO_INPUT, radioCard } from './styles';

/** 批量编辑权限 opens (or hides) the plugins to one subject; 批量撤销 takes that subject's grant away. */
export type BatchAction = 'open' | 'revoke';

const ROLE_OPTIONS = ['all:', 'role:admin', 'role:member'] as const;

function parseSubject(value: string): GrantSubject | null {
  if (!value) return null;
  if (value === 'all:') return { kind: 'all' };
  const [kind, id] = value.split(':', 2);
  return { kind: kind as GrantSubject['kind'], id };
}

/** A plugin with no rule lists 全员 without an id: it has no grant of its own to take away. */
function grantsDirectly(scope: ScopeItem[] | undefined, subject: GrantSubject): boolean {
  return (scope ?? []).some((item) => item.kind === subject.kind
    && (subject.kind === 'all' ? item.id !== undefined : item.id === subject.id));
}

/**
 * The v0.5 prototype's two batch dialogs for the hub's selection (admins): open
 * the plugins to a system role or a user group at one level (仅追加 / 提权, or
 * 覆盖为选定档位), hide them from it, or take its grants away.
 */
export default function BatchAccessDialog({
  plugins,
  action,
  onClose,
  onDone,
}: {
  /** ``scope`` is the row's who-may-use list, to count what 批量撤销 would remove. */
  plugins: Array<{ type: string; id: string; name: string; scope?: ScopeItem[] }>;
  action: BatchAction;
  onClose: () => void;
  onDone?: () => void;
}) {
  const { t, ready } = useTranslation('pluginAccess', { useSuspense: false });
  const toast = useToast();
  const [subject, setSubject] = useState('');
  const [level, setLevel] = useState<GrantLevel>('use');
  const [mode, setMode] = useState<'raise' | 'replace'>('raise');
  const [groups, setGroups] = useState<UserGroup[] | null>(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    pluginAccessAPI.groups().then((res) => setGroups(res.data)).catch(() => setGroups([]));
  }, []);

  // The first group, else every ordinary member, as the prototype opens on.
  useEffect(() => {
    if (subject || groups === null) return;
    const first = groups.find((group) => !group.disabled) ?? groups[0];
    setSubject(first ? `group:${first.id}` : 'role:member');
  }, [groups, subject]);

  if (!ready) return null;

  const target = parseSubject(subject);
  const revoking = action === 'revoke';
  const hiding = !revoking && level === 'deny';
  const hits = revoking && target ? plugins.filter((plugin) => grantsDirectly(plugin.scope, target)).length : 0;

  const run = async () => {
    if (!target) return;
    setRunning(true);
    setError(null);
    try {
      const res = await pluginAccessAPI.batch(
        plugins.map(({ type, id }) => ({ type, id })),
        target,
        revoking ? null : level,
        mode,
      );
      const { changed, skipped } = res.data;
      const preserved = skipped.filter((item) => item.reason.includes('更高')).length;
      const others = skipped.length - preserved;
      const message = revoking
        ? t('batch.doneRevoke', { changed })
        : hiding
          ? t('batch.doneDeny', { changed })
          : preserved > 0
            ? t('batch.donePreserved', { changed, count: preserved })
            : t('batch.doneOpen', { changed });
      toast.success(message, others > 0 ? t('batch.skipped', { count: others }) : undefined);
      notifyPluginAccessChanged();
      onDone?.();
      onClose();
    } catch (err) {
      setError(extractErrorMessage(err));
    } finally {
      setRunning(false);
    }
  };

  return (
    <AccessModal
      title={t(revoking ? 'batch.revokeTitle' : 'batch.title', { count: plugins.length })}
      subtitle={t(revoking ? 'batch.revokeSubtitle' : 'batch.subtitle')}
      closeLabel={t('dialog.close')}
      onClose={onClose}
      testId="batch-access-dialog"
      footer={(
        <>
          <button type="button" className={BTN} onClick={onClose}>{t('dialog.cancel')}</button>
          <button
            type="button"
            className={BTN_PRIMARY}
            disabled={!target || running || (revoking && hits === 0)}
            onClick={() => void run()}
          >
            {running && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
            {revoking ? t('batch.run.revoke', { count: hits }) : t(hiding ? 'batch.run.deny' : 'batch.run.open')}
          </button>
        </>
      )}
    >
      <div className="mb-3.5">
        <label htmlFor="batch-access-subject" className={FIELD_LABEL}>{t(revoking ? 'batch.revokeSubject' : 'batch.subject')}</label>
        <select id="batch-access-subject" className={`${INPUT} w-full`} value={subject} onChange={(event) => setSubject(event.target.value)}>
          <optgroup label={t('batch.roles')}>
            {ROLE_OPTIONS.map((value) => (
              <option key={value} value={value}>{t(`roles.${value === 'all:' ? 'all' : value.slice(5)}`)}</option>
            ))}
          </optgroup>
          {groups && groups.length > 0 && (
            <optgroup label={t('batch.groups')}>
              {groups.map((group) => (
                <option key={group.id} value={`group:${group.id}`}>
                  {group.disabled ? t('scope.disabled', { name: group.name }) : group.name}
                </option>
              ))}
            </optgroup>
          )}
        </select>
      </div>

      {revoking ? (
        <div className={INFO_BANNER_AMBER} data-testid="batch-revoke-hits">
          <Trans t={t} i18nKey="batch.revokeHits" values={{ count: hits }} components={{ strong: <strong /> }} />
        </div>
      ) : (
        <>
          <div className="mb-3.5">
            <label htmlFor="batch-access-level" className={FIELD_LABEL}>{t('batch.level')}</label>
            <select id="batch-access-level" className={`${INPUT} w-full`} value={level} onChange={(event) => setLevel(event.target.value as GrantLevel)}>
              {(['deny', 'view', 'use', 'edit'] as const).map((option) => (
                <option key={option} value={option}>{t(`batch.levels.${option}`)}</option>
              ))}
            </select>
          </div>
          {hiding ? (
            <div className={INFO_BANNER_AMBER} data-testid="batch-deny-warning">
              <strong>{t('batch.denyTitle')}</strong>
              {t('batch.denyWarning', { count: plugins.length })}
            </div>
          ) : (
            <div>
              <div className={FIELD_LABEL}>{t('batch.conflict')}</div>
              <div className="flex flex-col gap-2" role="radiogroup">
                <label className={radioCard(mode === 'raise')}>
                  <input type="radio" name="batch-mode" className={RADIO_INPUT} checked={mode === 'raise'} onChange={() => setMode('raise')} />
                  <div>
                    <div className="font-medium">{t('batch.onlyWiden')}</div>
                    <div className="text-xs text-slate-500">{t('batch.onlyWidenHint')}</div>
                  </div>
                </label>
                <label className={radioCard(mode === 'replace')}>
                  <input type="radio" name="batch-mode" className={RADIO_INPUT} checked={mode === 'replace'} onChange={() => setMode('replace')} />
                  <div>
                    <div className="font-medium">{t('batch.replace')}</div>
                    <div className="text-xs text-red-600">{t('batch.replaceHint')}</div>
                  </div>
                </label>
              </div>
            </div>
          )}
        </>
      )}
      {error && <p className="mt-3 text-[13px] text-red-600" role="alert">{error}</p>}
    </AccessModal>
  );
}
