import client from './client';
import type { HubFileContent, HubFileNode, HubSceneSuite } from './hub';

/** One line of a run-condition check. */
export interface SceneCheck {
  id: string;
  label: string;
  ok: boolean;
  detail?: string | null;
}

export interface SceneValidationResult {
  ok: boolean;
  checkedAt: number;
  configVersion: number;
  packageVersion?: string | null;
  checks: SceneCheck[];
  message?: string | null;
}

export interface SceneCapability {
  type: string;
  id: string;
  name?: string | null;
  optional: boolean;
  recognized: boolean;
}

export interface SceneVersionEntry {
  version: string;
  date?: string | null;
  title: string;
  changes: string[];
  configImpact?: string | null;
  dependencyImpact?: string | null;
  /** current: installed; available: newer, in the local catalog; history: older. */
  status: 'current' | 'available' | 'history';
}

export type SceneOperationType =
  | 'install' | 'update' | 'uninstall' | 'enable' | 'disable' | 'configure' | 'validate' | 'restoreConfig';
export type SceneOperationStatus = 'running' | 'success' | 'failed' | 'cancelled';

export interface SceneOperationRecord {
  id: string;
  suiteId: string;
  type: SceneOperationType;
  status: SceneOperationStatus;
  fromVersion?: string | null;
  toVersion?: string | null;
  operatorId?: string | null;
  operatorName?: string | null;
  startedAt: number;
  finishedAt?: number | null;
  reason?: string | null;
  configPreserved?: boolean | null;
}

export interface SceneDetail {
  suite: HubSceneSuite;
  manifestPath?: string | null;
  tagLabels: Record<string, string>;
  useCaseLabels: Record<string, string>;
  capabilities: SceneCapability[];
  readme?: string | null;
  readmeMissing: boolean;
  dependencies: Record<string, unknown>;
  permissions: Record<string, unknown>;
  localVersion?: string | null;
  installedVersion?: string | null;
  sourceLabel: string;
  installPath?: string | null;
  versions: SceneVersionEntry[];
  versionsNote?: string | null;
  updateRecords: SceneOperationRecord[];
  exportVersion?: string | null;
}

export interface SceneConfigOption {
  value: unknown;
  label: string;
  labelEn?: string | null;
}

export interface SceneConfigField {
  key: string;
  label: string;
  labelEn?: string | null;
  type: 'string' | 'text' | 'number' | 'integer' | 'boolean' | 'enum' | 'multiEnum' | 'secret' | 'url';
  required: boolean;
  default?: unknown;
  options: SceneConfigOption[];
  description: string;
  placeholder?: string | null;
  dependsOn?: string | null;
}

export interface SceneConfigView {
  suiteId: string;
  declared: boolean;
  error?: string | null;
  fields: SceneConfigField[];
  values: Record<string, unknown>;
  version: number;
  state?: 'unconfigured' | 'pending' | 'validated' | 'failed' | null;
  configured?: boolean | null;
  missing: string[];
  problems: Record<string, string>;
  validation?: SceneValidationResult | null;
  versions: Array<{
    version: number;
    savedAt: number;
    savedByName?: string | null;
    packageVersion?: string | null;
    validatedOk?: boolean | null;
    current: boolean;
  }>;
}

export interface SceneUpdateCheck {
  ok: boolean;
  targetVersion?: string | null;
  missing: SceneConfigField[];
  incompatible: Record<string, string>;
  prepared: Record<string, unknown>;
  message?: string | null;
}

export interface SceneGroup {
  id: string;
  name: string;
}

export interface SceneGroups {
  groups: SceneGroup[];
  /** suite id → group id */
  members: Record<string, string>;
}

/** The scenes the user pinned to the top navigation, in the order of their tabs. */
export interface ScenePins {
  ids: string[];
}

export interface SceneUse {
  kind: 'webui' | 'session';
  route?: string | null;
  title?: string | null;
  context?: string | null;
  name?: string | null;
}

export interface SceneRecordsPage {
  items: SceneOperationRecord[];
  total: number;
}

const base = (suiteId: string) => `/api/hub/scene-suites/${encodeURIComponent(suiteId)}`;

export const sceneSuitesAPI = {
  detail: (suiteId: string) => client.get<SceneDetail>(base(suiteId)),
  files: (suiteId: string) => client.get<HubFileNode | null>(`${base(suiteId)}/files`),
  fileContent: (suiteId: string, path: string) =>
    client.get<HubFileContent>(`${base(suiteId)}/files/content`, { params: { path } }),
  setEnabled: (suiteId: string, enabled: boolean) =>
    client.post<HubSceneSuite>(`${base(suiteId)}/enabled`, { enabled }),
  config: (suiteId: string) => client.get<SceneConfigView>(`${base(suiteId)}/config`),
  saveConfig: (suiteId: string, values: Record<string, unknown>, validate = false) =>
    client.put<SceneConfigView>(`${base(suiteId)}/config`, { values, validate }),
  saveSecret: (suiteId: string, key: string, value: string) =>
    client.put<SceneConfigView>(`${base(suiteId)}/config/secrets/${encodeURIComponent(key)}`, { value }),
  restoreConfig: (suiteId: string, version: number) =>
    client.post<SceneConfigView>(`${base(suiteId)}/config/restore`, { version }),
  updateCheck: (suiteId: string) => client.get<SceneUpdateCheck>(`${base(suiteId)}/update-check`),
  savePrepared: (suiteId: string, targetVersion: string, values: Record<string, unknown>) =>
    client.put<SceneUpdateCheck>(`${base(suiteId)}/config/prepared`, { targetVersion, values }),
  /** A secret field the version an update installs adds (kept apart until that update succeeds). */
  savePreparedSecret: (suiteId: string, targetVersion: string, key: string, value: string) =>
    client.put<SceneUpdateCheck>(`${base(suiteId)}/config/prepared/secrets/${encodeURIComponent(key)}`, { targetVersion, value }),
  validate: (suiteId: string) => client.post<SceneValidationResult>(`${base(suiteId)}/validate`),
  records: (suiteId: string, params?: { type?: string; status?: string; offset?: number; limit?: number }) =>
    client.get<SceneRecordsPage>(`${base(suiteId)}/records`, { params }),
  use: (suiteId: string) => client.post<SceneUse>(`${base(suiteId)}/use`),
  /** Delete a custom scene that is not installed (卸载并删除 calls it once the uninstall is done). */
  remove: (suiteId: string) => client.delete<{ deleted: boolean }>(base(suiteId)),
  attachSession: (suiteId: string, sessionId: string) =>
    client.post(`${base(suiteId)}/sessions/${encodeURIComponent(sessionId)}`),
  groups: () => client.get<SceneGroups>('/api/hub/scene-groups'),
  createGroup: (name: string, firstSuiteId?: string | null) =>
    client.post<SceneGroups>('/api/hub/scene-groups', { name, firstSuiteId: firstSuiteId || null }),
  renameGroup: (groupId: string, name: string) =>
    client.patch<SceneGroups>(`/api/hub/scene-groups/${encodeURIComponent(groupId)}`, { name }),
  reorderGroups: (ids: string[]) => client.put<SceneGroups>('/api/hub/scene-groups/order', { ids }),
  deleteGroup: (groupId: string) => client.delete<SceneGroups>(`/api/hub/scene-groups/${encodeURIComponent(groupId)}`),
  moveToGroup: (suiteId: string, groupId: string | null) =>
    client.put<SceneGroups>(`/api/hub/scene-groups/members/${encodeURIComponent(suiteId)}`, { groupId }),
  pin: (suiteId: string) => client.put<ScenePins>(`/api/hub/scene-pins/${encodeURIComponent(suiteId)}`),
  unpin: (suiteId: string) => client.delete<ScenePins>(`/api/hub/scene-pins/${encodeURIComponent(suiteId)}`),
};
