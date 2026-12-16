import { Shield, UserRound, Users } from 'lucide-react';
import type { TFunction } from 'i18next';
import type { AccessLevel, AccessSummary, GrantLevel, GrantSubject, ScopeItem } from '@/api/pluginAccess';

/** 可见 / 可使用 / 可编辑 / 不可见 … for a level. */
export function levelLabel(t: TFunction, level: AccessLevel | GrantLevel): string {
  return t(`level.${level}`);
}

// The v0.5 prototype's pill badge (.badge) and square tag (.badge-sq).
export const PILL = 'inline-flex items-center gap-1 whitespace-nowrap rounded-full border px-2 py-0.5 text-[11.5px] font-medium leading-snug';
export const SQUARE = 'inline-flex items-center gap-1 whitespace-nowrap rounded-[5px] px-1.5 py-px text-[11px]';
export const NEUTRAL_PILL = 'border-gray-200 bg-gray-100 text-slate-600';
export const NEUTRAL_SQUARE = 'bg-gray-100 text-slate-600';

/** The prototype's status badges: .badge-green / -amber / -red / -blue. */
export const TONE = {
  green: 'border-green-200 bg-green-50 text-green-700',
  amber: 'border-amber-200 bg-amber-50 text-amber-700',
  red: 'border-red-200 bg-red-50 text-red-600',
  blue: 'border-blue-200 bg-blue-50 text-blue-700',
  role: 'border-indigo-200 bg-indigo-50 text-indigo-700',
  group: 'border-teal-200 bg-teal-50 text-teal-700',
  personal: 'border-violet-200 bg-violet-50 text-violet-600',
  neutral: NEUTRAL_PILL,
} as const;

const LEVEL_CLASS: Record<string, string> = {
  edit: TONE.personal,
  use: TONE.green,
  view: TONE.amber,
  none: NEUTRAL_PILL,
  deny: TONE.red,
};

// Who a grant is for: everyone and the system roles in indigo, a group in teal, one colleague in violet.
const SUBJECT_CLASS: Record<ScopeItem['kind'], string> = {
  all: TONE.role,
  role: TONE.role,
  group: TONE.group,
  user: TONE.personal,
};

export function LevelBadge({ t, level }: { t: TFunction; level: AccessLevel | GrantLevel }) {
  return <span className={`${PILL} ${LEVEL_CLASS[level] ?? LEVEL_CLASS.view}`}>{levelLabel(t, level)}</span>;
}

/** 官方 or 个人 · owner. */
export function OwnershipBadge({ t, summary }: { t: TFunction; summary: Pick<AccessSummary, 'ownership' | 'ownerName' | 'isOwner'> }) {
  if (summary.ownership === 'personal') {
    const who = summary.isOwner ? t('ownership.mine') : (summary.ownerName || t('ownership.someone'));
    return (
      <span title={t('ownership.personalTip', { owner: who })} className={`${SQUARE} max-w-[10rem] bg-violet-50 text-violet-600`}>
        <span className="truncate">{t('ownership.personal')} · {who}</span>
      </span>
    );
  }
  return <span className={`${SQUARE} ${NEUTRAL_SQUARE}`}>{t('ownership.official')}</span>;
}

/** A subject's name as the prototype writes it: 全员（全部角色）, 管理员角色, a group's or a colleague's name. */
export function subjectName(t: TFunction, subject: Pick<GrantSubject, 'kind' | 'id'>, label?: string): string {
  if (subject.kind === 'all') return t('roles.all');
  if (subject.kind === 'role') return t(`roles.${subject.id === 'admin' ? 'admin' : 'member'}`);
  return label || subject.id || '';
}

/** The short form on badges: 全员, 角色: 管理员, 角色: 普通成员, or the name. */
function shortName(t: TFunction, item: ScopeItem): string {
  if (item.kind === 'all') return t('roles.short.all');
  if (item.kind === 'role') return t(`roles.short.${item.id === 'admin' ? 'admin' : 'member'}`);
  return item.label;
}

export function SubjectIcon({ kind, className = 'h-3 w-3 shrink-0' }: { kind: ScopeItem['kind']; className?: string }) {
  if (kind === 'all' || kind === 'role') return <Shield className={className} />;
  if (kind === 'group') return <Users className={className} />;
  return <UserRound className={className} />;
}

/** One grant as the prototype's formatGrantBadge: 全员 · 可使用, a disabled group in grey, a hidden one in red. */
export function ScopeBadge({ t, item }: { t: TFunction; item: ScopeItem }) {
  const name = shortName(t, item);
  if (item.inactive) {
    // A disabled group or account: the grant waits, so it is not shown as giving anything.
    return (
      <span title={item.kind === 'group' ? t('scope.disabledTip') : t('scope.inactiveTip', { who: name })} className={`${PILL} ${NEUTRAL_PILL} max-w-[13rem]`}>
        <SubjectIcon kind={item.kind} />
        <span className="truncate">{t('scope.disabled', { name })}</span>
      </span>
    );
  }
  const denied = item.level === 'deny';
  const tip = denied
    ? t('scope.denyTip')
    : t(item.kind === 'group' ? 'scope.groupTip' : item.kind === 'user' ? 'scope.userTip' : 'scope.roleTip');
  return (
    <span title={`${name} · ${levelLabel(t, item.level)}\n${tip}`} className={`${PILL} ${denied ? TONE.red : SUBJECT_CLASS[item.kind]} max-w-[13rem]`}>
      <SubjectIcon kind={item.kind} />
      <span className="truncate">{name}</span>
      <span className="shrink-0">· {levelLabel(t, item.level)}</span>
    </span>
  );
}

/** Who may use it, for managers: every grant in the rule's order, or 暂未开放. */
export function ScopeSummary({ t, scope }: { t: TFunction; scope: ScopeItem[] }) {
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-[5px]">
      {scope.length === 0 && <span className={`${PILL} ${NEUTRAL_PILL}`}>{t('scope.notOpened')}</span>}
      {scope.map((item) => <ScopeBadge key={`${item.kind}:${item.id ?? ''}`} t={t} item={item} />)}
    </div>
  );
}

/** A member's own access: the level, then where it comes from (我的权限). */
export function MyAccess({ t, summary }: { t: TFunction; summary: Pick<AccessSummary, 'level' | 'source'> }) {
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-[5px]">
      <LevelBadge t={t} level={summary.level} />
      {summary.source && <span className="text-xs text-slate-500">{summary.source}</span>}
    </div>
  );
}
