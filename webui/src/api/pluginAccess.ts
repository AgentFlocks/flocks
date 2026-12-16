import client from './client';
import type { HubPluginType } from './hub';

/** What one user may do with one plugin: nothing, find it, use it, or change it. */
export type AccessLevel = 'none' | 'view' | 'use' | 'edit';
/** A grant's level; ``deny`` (admins only) hides the plugin from its subject whatever else says. */
export type GrantLevel = 'deny' | 'view' | 'use' | 'edit';
/** Everyone, a system role (``admin`` / ``member``), a user group, or one colleague. */
export type GrantSubjectKind = 'all' | 'role' | 'group' | 'user';
export type SystemRole = 'admin' | 'member';

export interface GrantSubject {
  kind: GrantSubjectKind;
  id?: string;
}

export interface Grant {
  subject: GrantSubject;
  level: GrantLevel;
}

export interface GrantView extends Grant {
  label: string;
  /** A group that was disabled or deleted, an account that left: it grants nothing now. */
  inactive: boolean;
  /** How many enabled accounts the grant reaches (当前覆盖 N 名启用成员). */
  members: number;
}

export interface AccessSettings {
  /** What a new plugin from the hub starts as: open to everyone, or to nobody yet. */
  new_plugin_default: 'all' | 'none';
  /** Members see the official plugins opened to others and may ask for them. */
  members_can_discover: boolean;
}

export interface PluginAccessStatus {
  enabled: boolean;
  isAdmin: boolean;
  userId?: string;
  /** Requests waiting for this user (admins: shares and use requests; anyone: transfers offered). */
  pending: number;
  groups?: string[];
  settings?: AccessSettings;
}

export interface AccessRequest {
  id: string;
  kind: 'use' | 'share' | 'transfer';
  type: HubPluginType;
  plugin_id: string;
  plugin_name: string;
  requester_id: string;
  requester_name: string;
  target_user_id?: string | null;
  target_user_name?: string | null;
  proposed_grants: Grant[];
  note: string;
  status: 'pending' | 'approved' | 'rejected' | 'invalid' | 'cancelled';
  created_at: number;
  decided_at?: number | null;
  decided_by_name?: string | null;
  decision_note?: string;
  canDecide?: boolean;
  canCancel?: boolean;
  /** A transfer: the shares the new owner takes over (延续有效共享：N 条). */
  sharesKept?: number;
}

export interface PluginAccessView {
  type: HubPluginType;
  id: string;
  name: string;
  enabled: boolean;
  hasCode: boolean;
  risk: string;
  ownership: 'official' | 'personal';
  ownerId?: string | null;
  ownerName?: string | null;
  level: AccessLevel;
  /** Where the level comes from (个人插件所有者（天然可用）, 用户组：X …). */
  source: string;
  /** The user asked to use it and an admin has yet to decide (已申请). */
  requested: boolean;
  canManage: boolean;
  canEdit: boolean;
  isOwner: boolean;
  hasRule: boolean;
  /** No rule yet: everyone may use it, as every plugin before the rules. */
  everyoneByDefault: boolean;
  /** Managers only. */
  grants?: GrantView[];
  pending?: AccessRequest[];
}

export interface ScopeItem {
  label: string;
  level: GrantLevel;
  kind: GrantSubjectKind;
  id?: string;
  /** The group or account is disabled: the grant is paused. */
  inactive?: boolean;
}

/** A list row's access: the user's own level, the owner, and (to managers) who may use it. */
export interface AccessSummary {
  level: AccessLevel;
  ownership: 'official' | 'personal';
  ownerName?: string | null;
  isOwner: boolean;
  canManage: boolean;
  canEdit: boolean;
  hasCode: boolean;
  scope?: ScopeItem[];
  /** Where the level comes from, as 我的权限 says it. */
  source?: string;
  /** The user's request to use it waits for an admin (members, 可见 only). */
  requested?: boolean;
  /** Admins: the level the 权限 row files the plugin under (their own as a user). */
  shownLevel?: AccessLevel;
  /** Admins: how open the plugin is, the 授权范围 column's sort key. */
  grantRank?: number;
}

export interface AccessPreview {
  members: number;
  usableAfter: number;
  gain: string[];
  lose: string[];
  needsApproval: boolean;
}

export interface UserGroup {
  id: string;
  name: string;
  description: string;
  members: string[];
  memberNames: Record<string, string>;
  disabled: boolean;
  pluginCount: number;
}

export interface GroupPlugin {
  type: HubPluginType;
  id: string;
  name: string;
  level: GrantLevel;
  hasCode: boolean;
  /** 官方, or a colleague's personal plugin (older servers leave it out). */
  ownership?: 'official' | 'personal';
}

/** A group anyone may share with: its name and size, not who is in it. */
export interface ShareTarget {
  id: string;
  name: string;
  description: string;
  memberCount: number;
}

export interface ColleagueAccount {
  id: string;
  name: string;
  role: string;
  active: boolean;
}

export interface OwnedPlugin {
  type: HubPluginType;
  id: string;
  name: string;
}

const base = '/api/plugin-access';
const plugin = (type: string, id: string) => `${base}/plugins/${encodeURIComponent(type)}/${encodeURIComponent(id)}`;

export const pluginAccessAPI = {
  status: () => client.get<PluginAccessStatus>(`${base}/status`),
  settings: () => client.get<AccessSettings>(`${base}/settings`),
  saveSettings: (settings: AccessSettings) => client.put<AccessSettings>(`${base}/settings`, settings),
  users: () => client.get<ColleagueAccount[]>(`${base}/users`),
  shareTargets: () => client.get<ShareTarget[]>(`${base}/share-targets`),

  groups: () => client.get<UserGroup[]>(`${base}/groups`),
  createGroup: (body: { name: string; description?: string; members?: string[] }) =>
    client.post<UserGroup>(`${base}/groups`, body),
  updateGroup: (id: string, body: { name?: string; description?: string; disabled?: boolean; members?: string[] }) =>
    client.put<UserGroup>(`${base}/groups/${encodeURIComponent(id)}`, body),
  deleteGroup: (id: string) => client.delete<{ grantsRemoved: number }>(`${base}/groups/${encodeURIComponent(id)}`),
  groupImpact: (id: string) => client.get<{ members: number; plugins: number }>(`${base}/groups/${encodeURIComponent(id)}/impact`),
  groupPlugins: (id: string) => client.get<GroupPlugin[]>(`${base}/groups/${encodeURIComponent(id)}/plugins`),

  plugin: (type: string, id: string) => client.get<PluginAccessView>(plugin(type, id)),
  setGrants: (type: string, id: string, grants: Grant[], note = '') =>
    client.put<{ status: 'applied' | 'pending'; request: AccessRequest | null }>(plugin(type, id), { grants, note }),
  preview: (type: string, id: string, grants: Grant[]) =>
    client.post<AccessPreview>(`${plugin(type, id)}/preview`, { grants }),
  requestUse: (type: string, id: string, note = '') =>
    client.post<AccessRequest>(`${plugin(type, id)}/request-use`, { note }),
  transfer: (type: string, id: string, to: string, note = '') =>
    client.post<AccessRequest>(`${plugin(type, id)}/transfer`, { to, note }),

  /** ``raise`` (仅追加 / 提权) keeps a higher level the subject has; ``replace`` (覆盖为选定档位) sets it. */
  batch: (
    plugins: Array<{ type: string; id: string }>,
    subject: GrantSubject,
    level: GrantLevel | null,
    mode: 'raise' | 'replace' = 'raise',
  ) =>
    client.post<{ changed: number; skipped: Array<{ type: string; id: string; reason: string }> }>(
      `${base}/batch`, { plugins, subject, level, mode },
    ),
  summaries: (type: string, ids: string[]) =>
    client.post<{ enabled: boolean; items: Record<string, AccessSummary> }>(`${base}/summaries`, { type, ids }),

  requests: (status?: 'pending' | 'done') =>
    client.get<AccessRequest[]>(`${base}/requests`, { params: status ? { status } : undefined }),
  approve: (id: string, note = '') => client.post<AccessRequest>(`${base}/requests/${encodeURIComponent(id)}/approve`, { note }),
  reject: (id: string, note = '') => client.post<AccessRequest>(`${base}/requests/${encodeURIComponent(id)}/reject`, { note }),
  cancel: (id: string) => client.post<AccessRequest>(`${base}/requests/${encodeURIComponent(id)}/cancel`),

  owned: (userId: string) => client.get<OwnedPlugin[]>(`${base}/users/${encodeURIComponent(userId)}/owned`),
  handoff: (userId: string, to: string) =>
    client.post<{ moved: number }>(`${base}/users/${encodeURIComponent(userId)}/handoff`, { to }),
};
