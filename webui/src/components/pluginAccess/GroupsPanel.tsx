import { useCallback, useEffect, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import { ChevronDown, ChevronRight, Loader2, Pencil, Plus, Search, Trash2, Users } from 'lucide-react';
import { useToast } from '@/components/common/Toast';
import { requestConfirm } from '@/components/common/ConfirmDialog';
import {
  pluginAccessAPI,
  type ColleagueAccount,
  type GroupPlugin,
  type UserGroup,
} from '@/api/pluginAccess';
import { notifyPluginAccessChanged } from '@/hooks/usePluginAccessStatus';
import { extractErrorMessage } from '@/utils/error';
import AccessModal, { BUTTON_PRIMARY, BUTTON_SECONDARY } from './AccessModal';
import { LevelBadge } from './AccessBadges';

const INPUT_CLASS = 'w-full rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm text-gray-800 outline-none focus:border-slate-400 focus:ring-2 focus:ring-slate-200';
const SMALL_BUTTON = 'inline-flex items-center gap-1 whitespace-nowrap rounded-md border border-gray-200 bg-white px-2 py-1 text-xs text-gray-700 hover:bg-gray-50 disabled:opacity-50';

/** The user groups (admins manage them, members see their own), with the plugins each group opens. */
export default function GroupsPanel({ isAdmin }: { isAdmin: boolean }) {
  const { t, ready } = useTranslation('pluginAccess', { useSuspense: false });
  if (!ready) return <div className="flex h-32 items-center justify-center"><Loader2 className="h-5 w-5 animate-spin text-gray-400" /></div>;
  return <GroupsTab t={t} isAdmin={isAdmin} />;
}

function GroupsTab({ t, isAdmin }: { t: TFunction; isAdmin: boolean }) {
  const toast = useToast();
  const [groups, setGroups] = useState<UserGroup[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState<UserGroup | 'new' | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      setGroups((await pluginAccessAPI.groups()).data);
    } catch (err) {
      setGroups([]);
      setError(extractErrorMessage(err));
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  const toggleDisabled = async (group: UserGroup) => {
    setBusy(group.id);
    try {
      if (!group.disabled) {
        const impact = (await pluginAccessAPI.groupImpact(group.id)).data;
        const ok = await requestConfirm({
          title: t('groups.disableTitle', { name: group.name }),
          description: t('groups.disableImpact', { members: impact.members, plugins: impact.plugins }),
          confirmText: t('groups.disable'),
          variant: 'warning',
        });
        if (!ok) return;
      }
      await pluginAccessAPI.updateGroup(group.id, { disabled: !group.disabled });
      toast.success(group.disabled ? t('groups.enabledDone') : t('groups.disabledDone'));
      notifyPluginAccessChanged();
      await load();
    } catch (err) {
      toast.error(t('groups.failed'), extractErrorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const remove = async (group: UserGroup) => {
    setBusy(group.id);
    try {
      const impact = (await pluginAccessAPI.groupImpact(group.id)).data;
      const ok = await requestConfirm({
        title: t('groups.deleteTitle', { name: group.name }),
        description: t('groups.deleteImpact', { members: impact.members, plugins: impact.plugins }),
        confirmText: t('groups.delete'),
        variant: 'danger',
      });
      if (!ok) return;
      await pluginAccessAPI.deleteGroup(group.id);
      toast.success(t('groups.deletedDone'));
      notifyPluginAccessChanged();
      await load();
    } catch (err) {
      toast.error(t('groups.failed'), extractErrorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <p className="text-sm text-gray-500">{isAdmin ? t('groups.hintAdmin') : t('groups.hintMember')}</p>
        {isAdmin && (
          <button type="button" className={`${BUTTON_PRIMARY} ml-auto`} onClick={() => setEditing('new')}>
            <Plus className="h-4 w-4" />{t('groups.create')}
          </button>
        )}
      </div>
      {error && <p className="mb-3 text-sm text-red-600" role="alert">{error}</p>}
      {groups === null ? (
        <div className="flex h-32 items-center justify-center"><Loader2 className="h-5 w-5 animate-spin text-gray-400" /></div>
      ) : groups.length === 0 ? (
        <div className="rounded-xl border border-dashed border-gray-200 px-4 py-12 text-center text-sm text-gray-400">
          {isAdmin ? t('groups.emptyAdmin') : t('groups.emptyMember')}
        </div>
      ) : (
        <ul className="divide-y divide-gray-100 rounded-xl border border-gray-200 bg-white" data-testid="access-groups">
          {groups.map((group) => {
            const memberNames = group.members.map((id) => group.memberNames[id] ?? id);
            return (
              <li key={group.id}>
                <div className="flex flex-wrap items-center gap-3 px-4 py-3">
                  <button
                    type="button"
                    className="flex min-w-0 flex-1 items-start gap-2 text-left"
                    aria-expanded={open === group.id}
                    onClick={() => setOpen((current) => (current === group.id ? null : group.id))}
                  >
                    {open === group.id ? <ChevronDown className="mt-0.5 h-4 w-4 shrink-0 text-gray-400" /> : <ChevronRight className="mt-0.5 h-4 w-4 shrink-0 text-gray-400" />}
                    <span className="min-w-0">
                      <span className="flex flex-wrap items-center gap-2">
                        <span className="truncate font-medium text-gray-900">{group.name}</span>
                        {group.disabled && <span className="rounded bg-gray-100 px-1.5 py-0.5 text-[11px] text-gray-500">{t('groups.disabled')}</span>}
                      </span>
                      {group.description && <span className="block truncate text-xs text-gray-500">{group.description}</span>}
                      <span className="mt-0.5 block truncate text-xs text-gray-400" title={memberNames.join('、')}>
                        <Users className="mr-1 inline h-3 w-3" />
                        {t('groups.members', { count: group.members.length })}
                        {memberNames.length > 0 && ` · ${memberNames.slice(0, 5).join('、')}${memberNames.length > 5 ? '…' : ''}`}
                        {' · '}{t('groups.plugins', { count: group.pluginCount })}
                      </span>
                    </span>
                  </button>
                  {isAdmin && (
                    <div className="flex shrink-0 flex-wrap items-center gap-1">
                      {busy === group.id && <Loader2 className="h-3.5 w-3.5 animate-spin text-gray-400" />}
                      <button type="button" className={SMALL_BUTTON} disabled={busy !== null} onClick={() => setEditing(group)}>
                        <Pencil className="h-3 w-3" />{t('groups.edit')}
                      </button>
                      <button type="button" className={SMALL_BUTTON} disabled={busy !== null} onClick={() => void toggleDisabled(group)}>
                        {group.disabled ? t('groups.enable') : t('groups.disable')}
                      </button>
                      <button type="button" className={`${SMALL_BUTTON} text-red-600`} disabled={busy !== null} onClick={() => void remove(group)}>
                        <Trash2 className="h-3 w-3" />{t('groups.delete')}
                      </button>
                    </div>
                  )}
                </div>
                {open === group.id && <GroupPluginsList t={t} groupId={group.id} />}
              </li>
            );
          })}
        </ul>
      )}
      {editing && (
        <GroupEditor
          t={t}
          group={editing === 'new' ? null : editing}
          onClose={() => setEditing(null)}
          onSaved={() => {
            setEditing(null);
            notifyPluginAccessChanged();
            void load();
          }}
        />
      )}
    </div>
  );
}

function GroupPluginsList({ t, groupId }: { t: TFunction; groupId: string }) {
  const [items, setItems] = useState<GroupPlugin[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    pluginAccessAPI.groupPlugins(groupId)
      .then((res) => setItems(res.data))
      .catch((err) => { setItems([]); setError(extractErrorMessage(err)); });
  }, [groupId]);
  return (
    <div className="border-t border-gray-100 bg-gray-50 px-4 py-3 pl-10 max-md:pl-4">
      {error && <p className="text-xs text-red-600">{error}</p>}
      {items === null ? (
        <Loader2 className="h-4 w-4 animate-spin text-gray-400" />
      ) : items.length === 0 ? (
        <p className="text-xs text-gray-400">{t('groups.noPlugins')}</p>
      ) : (
        <ul className="space-y-1.5">
          {items.map((item) => (
            <li key={`${item.type}:${item.id}`} className="flex items-center gap-2 text-xs">
              <span className="w-14 shrink-0 text-gray-400">{t(`types.${item.type}`, { defaultValue: item.type })}</span>
              <span className="min-w-0 flex-1 truncate text-gray-700">{item.name}</span>
              <LevelBadge t={t} level={item.level} />
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function GroupEditor({ t, group, onClose, onSaved }: {
  t: TFunction;
  group: UserGroup | null;
  onClose: () => void;
  onSaved: () => void;
}) {
  const [name, setName] = useState(group?.name ?? '');
  const [description, setDescription] = useState(group?.description ?? '');
  const [members, setMembers] = useState<string[]>(group?.members ?? []);
  const [users, setUsers] = useState<ColleagueAccount[] | null>(null);
  const [query, setQuery] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    pluginAccessAPI.users().then((res) => setUsers(res.data)).catch(() => setUsers([]));
  }, []);

  const shown = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return (users ?? []).filter((user) => !needle || user.name.toLowerCase().includes(needle));
  }, [query, users]);

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      if (group) await pluginAccessAPI.updateGroup(group.id, { name: name.trim(), description: description.trim(), members });
      else await pluginAccessAPI.createGroup({ name: name.trim(), description: description.trim(), members });
      onSaved();
    } catch (err) {
      setError(extractErrorMessage(err));
    } finally {
      setSaving(false);
    }
  };

  return (
    <AccessModal
      title={group ? t('groups.editTitle', { name: group.name }) : t('groups.createTitle')}
      closeLabel={t('dialog.close')}
      onClose={onClose}
      width="max-w-lg"
      testId="group-editor"
      footer={(
        <>
          <button type="button" className={BUTTON_SECONDARY} onClick={onClose}>{t('dialog.cancel')}</button>
          <button type="button" className={BUTTON_PRIMARY} disabled={!name.trim() || saving} onClick={() => void save()}>
            {saving && <Loader2 className="h-4 w-4 animate-spin" />}
            {t('dialog.save')}
          </button>
        </>
      )}
    >
      <label className="block">
        <span className="text-xs font-medium text-gray-500">{t('groups.name')}</span>
        <input className={`${INPUT_CLASS} mt-1`} maxLength={64} value={name} onChange={(event) => setName(event.target.value)} />
      </label>
      <label className="mt-3 block">
        <span className="text-xs font-medium text-gray-500">{t('groups.description')}</span>
        <input className={`${INPUT_CLASS} mt-1`} maxLength={200} value={description} onChange={(event) => setDescription(event.target.value)} />
      </label>
      <div className="mt-3">
        <div className="flex items-center justify-between">
          <span className="text-xs font-medium text-gray-500">{t('groups.membersTitle', { count: members.length })}</span>
          <label className="relative block w-44">
            <Search className="pointer-events-none absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-gray-400" />
            <input
              className="w-full rounded-md border border-gray-200 py-1 pl-7 pr-2 text-xs outline-none focus:border-slate-400"
              placeholder={t('groups.searchMembers')}
              aria-label={t('groups.searchMembers')}
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
          </label>
        </div>
        <div className="mt-2 max-h-56 overflow-y-auto rounded-lg border border-gray-200">
          {users === null ? (
            <div className="p-3"><Loader2 className="h-4 w-4 animate-spin text-gray-400" /></div>
          ) : shown.length === 0 ? (
            <p className="p-3 text-xs text-gray-400">{t('groups.noUsers')}</p>
          ) : shown.map((user) => {
            const on = members.includes(user.id);
            return (
              <label key={user.id} className="flex cursor-pointer items-center gap-2 border-b border-gray-100 px-3 py-2 text-sm last:border-b-0 hover:bg-gray-50">
                <input
                  type="checkbox"
                  className="accent-red-600"
                  checked={on}
                  onChange={() => setMembers((current) => (on ? current.filter((id) => id !== user.id) : [...current, user.id]))}
                />
                <span className="min-w-0 flex-1 truncate text-gray-800">{user.name}</span>
                {user.role === 'admin' && <span className="text-[11px] text-gray-400">{t('groups.admin')}</span>}
              </label>
            );
          })}
        </div>
      </div>
      {error && <p className="mt-3 text-sm text-red-600" role="alert">{error}</p>}
    </AccessModal>
  );
}
