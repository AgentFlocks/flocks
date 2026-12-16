import { useEffect, useMemo, useState } from 'react';
import type { TFunction } from 'i18next';
import { Trans } from 'react-i18next';
import type { HubPluginType } from '@/api/hub';
import {
  pluginAccessAPI,
  type ColleagueAccount,
  type GrantLevel,
  type GrantSubject,
  type PluginAccessView,
} from '@/api/pluginAccess';
import AccessModal from './AccessModal';
import { BTN, BTN_PRIMARY, FIELD_HINT, FIELD_LABEL, INFO_BANNER_AMBER, INPUT, RADIO_INPUT, radioCard } from './styles';

/** A plugin this one calls (its manifest's skills and tools, a workflow's tools and sub-workflows). */
export interface PluginDependency {
  type: 'skill' | 'tool' | 'workflow';
  id: string;
}

export interface AddGrantResult {
  subject: GrantSubject;
  level: GrantLevel;
  /** The plugins to open to the same subject as 可使用 (admins, 一键补齐): the ones a run checks. */
  deps: Array<{ type: HubPluginType; id: string }>;
}

interface GroupOption {
  id: string;
  name: string;
  count: number;
  disabled: boolean;
}

const RANK: Record<string, number> = { none: 0, view: 1, use: 2, edit: 3 };

export function subjectKey(subject: Pick<GrantSubject, 'kind' | 'id'>): string {
  return subject.kind === 'all' ? 'all:' : `${subject.kind}:${subject.id ?? ''}`;
}

export function parseSubjectKey(key: string): GrantSubject {
  const [kind, ...rest] = key.split(':');
  const id = rest.join(':');
  return kind === 'all' ? { kind: 'all' } : { kind: kind as GrantSubject['kind'], id };
}

/**
 * Whether *subject* can already use a dependency: no rule (everyone may), a
 * grant to everyone or to every member, or its own grant, at 可使用 or more.
 * Admins use official plugins whatever the grants say.
 */
function covered(dep: PluginAccessView, subject: GrantSubject): boolean {
  if (dep.everyoneByDefault || !dep.hasRule) return true;
  if (subject.kind === 'role' && subject.id === 'admin' && dep.ownership === 'official') return true;
  return (dep.grants ?? []).some((grant) => {
    if (grant.inactive || grant.level === 'deny' || RANK[grant.level] < RANK.use) return false;
    if (grant.subject.kind === 'all') return true;
    if (grant.subject.kind === 'role' && grant.subject.id === 'member' && !(subject.kind === 'role' && subject.id === 'admin')) return true;
    return subjectKey(grant.subject) === subjectKey(subject);
  });
}

/**
 * 添加授权对象 (the v0.5 prototype's addGrant modal): a system role, a user
 * group or a colleague, then one of the levels as radio cards.  An admin sees
 * 不可见 and, when this plugin calls plugins the subject may not use yet, can
 * open those too in the same step.
 */
export default function AddGrantModal({
  t,
  view,
  name,
  admin,
  deps,
  existing,
  onClose,
  onSubmit,
}: {
  t: TFunction;
  view: PluginAccessView;
  name: string;
  admin: boolean;
  deps: PluginDependency[];
  /** The subjects that already have a grant (the first free group is picked). */
  existing: string[];
  onClose: () => void;
  onSubmit: (result: AddGrantResult) => Promise<void>;
}) {
  const personal = view.ownership === 'personal';
  const [users, setUsers] = useState<ColleagueAccount[]>([]);
  const [groups, setGroups] = useState<GroupOption[] | null>(null);
  const [target, setTarget] = useState('');
  const [level, setLevel] = useState<GrantLevel>('use');
  const [autoDeps, setAutoDeps] = useState(true);
  const [depViews, setDepViews] = useState<Array<PluginDependency & { view: PluginAccessView }>>([]);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let cancelled = false;
    pluginAccessAPI.users().then((res) => { if (!cancelled) setUsers(res.data); }).catch(() => undefined);
    const loadGroups = admin
      ? pluginAccessAPI.groups().then((res) => res.data.map((group) => ({
        id: group.id, name: group.name, count: group.members.length, disabled: group.disabled,
      })))
      : pluginAccessAPI.shareTargets().then((res) => res.data.map((group) => ({
        id: group.id, name: group.name, count: group.memberCount, disabled: false,
      })));
    loadGroups
      .then((list) => { if (!cancelled) setGroups(list); })
      .catch(() => { if (!cancelled) setGroups([]); });
    return () => { cancelled = true; };
  }, [admin]);

  // What each dependency's rule says, to tell which ones the subject would still miss.
  useEffect(() => {
    if (!admin || deps.length === 0) return undefined;
    let cancelled = false;
    Promise.all(deps.map((dep) => pluginAccessAPI.plugin(dep.type, dep.id)
      .then((res) => ({ ...dep, view: res.data }))
      .catch(() => null)))
      .then((list) => { if (!cancelled) setDepViews(list.filter((item): item is PluginDependency & { view: PluginAccessView } => item !== null)); });
    return () => { cancelled = true; };
  }, [admin, deps]);

  // The first group without a grant yet, else every ordinary member (the prototype's default).
  useEffect(() => {
    if (target || groups === null) return;
    const free = groups.find((group) => !group.disabled && !existing.includes(`group:${group.id}`));
    setTarget(free ? `group:${free.id}` : 'role:member');
  }, [existing, groups, target]);

  const active = users.filter((user) => user.active);
  const roleCount = (role: 'all' | 'admin' | 'member') => (role === 'all'
    ? active.length
    : active.filter((user) => (role === 'admin' ? user.role === 'admin' : user.role !== 'admin')).length);
  const colleagues = (personal || admin) ? active.filter((user) => user.id !== view.ownerId) : [];

  const subject = target ? parseSubjectKey(target) : null;
  const toEveryone = subject?.kind === 'all' || (subject?.kind === 'role' && subject.id === 'member');
  const needApproval = !admin && personal && toEveryone;
  const editable = personal && !view.hasCode && (view.type === 'skill' || view.type === 'agent');
  const editDesc = !personal
    ? t('addGrant.tiers.edit.descOfficial')
    : view.hasCode
      ? t('addGrant.tiers.edit.descCode')
      : editable ? t('addGrant.tiers.edit.desc') : t('addGrant.tiers.edit.descType');
  const tiers: Array<{ id: GrantLevel; name: string; desc: string; disabled?: boolean }> = [
    ...(admin ? [{ id: 'deny' as const, name: t('addGrant.tiers.deny.name'), desc: t('addGrant.tiers.deny.desc') }] : []),
    { id: 'view', name: t('addGrant.tiers.view.name'), desc: t('addGrant.tiers.view.desc') },
    { id: 'use', name: t('addGrant.tiers.use.name'), desc: t('addGrant.tiers.use.desc') },
    { id: 'edit', name: t('addGrant.tiers.edit.name'), desc: editDesc, disabled: !editable },
  ];

  // By the plugin each view is about: the tools a workflow node calls come from the plugin a run checks.
  const missing = useMemo(() => {
    if (!admin || !subject || (level !== 'use' && level !== 'edit')) return [];
    const short = depViews.filter((dep) => !covered(dep.view, subject));
    return short.filter((dep, index) => short.findIndex((other) => other.view.type === dep.view.type && other.view.id === dep.view.id) === index);
  }, [admin, depViews, level, subject]);

  const submit = async () => {
    if (!subject) return;
    setSaving(true);
    try {
      await onSubmit({ subject, level, deps: autoDeps ? missing.map(({ view: dep }) => ({ type: dep.type, id: dep.id })) : [] });
    } finally {
      setSaving(false);
    }
  };

  return (
    <AccessModal
      title={t('addGrant.title', { name })}
      subtitle={t('addGrant.subtitle')}
      closeLabel={t('dialog.close')}
      onClose={onClose}
      testId="add-grant-modal"
      footer={(
        <>
          <button type="button" className={BTN} onClick={onClose}>{t('dialog.cancel')}</button>
          <button type="button" className={BTN_PRIMARY} disabled={!subject || saving} onClick={() => void submit()}>
            {needApproval ? t('addGrant.submit') : t('addGrant.save')}
          </button>
        </>
      )}
    >
      <div className="mb-3.5">
        <label className={FIELD_LABEL} htmlFor="add-grant-target">
          {personal || admin ? t('addGrant.target') : t('addGrant.targetNoUsers')}
        </label>
        <select id="add-grant-target" className={`${INPUT} w-full`} value={target} onChange={(event) => setTarget(event.target.value)}>
          <optgroup label={t('addGrant.roles')}>
            {(['all', 'admin', 'member'] as const).map((role) => (
              <option key={role} value={role === 'all' ? 'all:' : `role:${role}`}>
                {t('addGrant.roleOption', { name: t(`roles.${role}`), count: roleCount(role) })}
              </option>
            ))}
          </optgroup>
          {groups && groups.length > 0 && (
            <optgroup label={t('addGrant.groups')}>
              {groups.map((group) => (
                <option key={group.id} value={`group:${group.id}`}>
                  {t(group.disabled ? 'addGrant.groupDisabledOption' : 'addGrant.groupOption', { name: group.name, count: group.count })}
                </option>
              ))}
            </optgroup>
          )}
          {colleagues.length > 0 && (
            <optgroup label={t('addGrant.users')}>
              {colleagues.map((user) => <option key={user.id} value={`user:${user.id}`}>{user.name}</option>)}
            </optgroup>
          )}
        </select>
        {needApproval && <div className={`${FIELD_HINT} text-amber-700`}>{t('addGrant.approvalHint')}</div>}
        {!admin && view.hasCode && !needApproval && <div className={`${FIELD_HINT} text-amber-700`}>{t('addGrant.codeHint')}</div>}
      </div>

      <div className="mb-3.5">
        <div className={FIELD_LABEL}>{admin ? t('addGrant.tierAdmin') : t('addGrant.tierMember')}</div>
        <div className="flex flex-col gap-2" role="radiogroup">
          {tiers.map((tier) => (
            <label key={tier.id} className={radioCard(level === tier.id, tier.disabled)}>
              <input
                type="radio"
                name="grant_tier"
                className={RADIO_INPUT}
                checked={level === tier.id}
                disabled={tier.disabled}
                onChange={() => setLevel(tier.id)}
              />
              <div>
                <div className="font-medium">{tier.name}</div>
                <div className="text-xs text-slate-500">{tier.desc}</div>
              </div>
            </label>
          ))}
        </div>
      </div>

      {missing.length > 0 && (
        <div className={INFO_BANNER_AMBER} data-testid="add-grant-missing-deps">
          <Trans
            t={t}
            i18nKey="addGrant.missingDeps"
            values={{ count: missing.length, names: missing.map((dep) => dep.view.name || dep.id).join('、') }}
            components={{ strong: <strong /> }}
          />
          <label className="mt-2 flex cursor-pointer items-center gap-[7px]">
            <input type="checkbox" className="accent-red-600" checked={autoDeps} onChange={(event) => setAutoDeps(event.target.checked)} />
            <span>{t('addGrant.autoDeps')}</span>
          </label>
        </div>
      )}
    </AccessModal>
  );
}
