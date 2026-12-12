import client, { getApiBase } from './client';
import { extractServerMessage } from '@/utils/error';
import type { AccessSummary } from './pluginAccess';

export type HubPluginType = 'skill' | 'agent' | 'tool' | 'device' | 'workflow' | 'webui' | 'component';
export type HubPluginState =
  | 'available'
  | 'installed'
  | 'partial'
  | 'updateAvailable'
  | 'localOnly'
  | 'broken'
  | 'incompatible';

export interface HubCatalogEntry {
  id: string;
  type: HubPluginType;
  name: string;
  nameCn?: string;
  description: string;
  descriptionCn?: string;
  version: string;
  category: string;
  tags: string[];
  useCases: string[];
  domains: string[];
  capabilities: string[];
  trust: string;
  riskLevel: string;
  state: HubPluginState;
  installedVersion?: string;
  source: string;
  manifestPath: string;
  installPath?: string;
  native: boolean;
  brokenReason?: string;
  /** Installed through a Rex conversation instead of copying files (``rea``: the REA plugin). */
  guidedInstall?: { kind: string; title?: string } | null;
  /**
   * With the plugin rules on: what the signed-in user may do with it, and (for
   * managers) who may use it.  ``runtimeId`` is the plugin's own id when it
   * differs from the hub's; ``subjectLevel`` the level of the subject an admin
   * filtered by.
   */
  access?: (AccessSummary & { runtimeId?: string; subjectLevel?: string }) | null;
}

/** Who may use a plugin installed from the hub (the plugin rules; left out, the install default). */
export interface HubInstallAccess {
  /** Everyone, every member (the 普通成员 role), the groups below, or nobody yet. */
  access: 'all' | 'role_member' | 'groups' | 'none';
  groups: string[];
}

export interface HubManifest extends HubCatalogEntry {
  schemaVersion: string;
  author?: string;
  license?: string;
  homepage?: string;
  components?: Array<{
    type: HubPluginType;
    id: string;
    optional?: boolean;
  }>;
  dependencies: Record<string, string[]>;
  permissions: {
    tools: string[];
    network: boolean;
    shell: boolean;
    filesystem: string;
  };
  risk: {
    level: string;
    reasons: string[];
  };
  entrypoints: string[];
  checksums: Record<string, string>;
}

export type HubInstallProgressStatus = 'pending' | 'installing' | 'installed' | 'skipped' | 'failed' | 'completed';

export interface HubInstallProgressItem {
  type: HubPluginType;
  id: string;
  name?: string;
  nameCn?: string;
  optional?: boolean;
  status: HubInstallProgressStatus;
  message?: string;
}

export interface HubInstallProgressEvent {
  event: 'start' | 'item' | 'complete' | 'error';
  id: string;
  type: HubPluginType;
  name: string;
  nameCn?: string;
  total: number;
  item?: HubInstallProgressItem;
  items?: HubInstallProgressItem[];
  record?: unknown;
  message?: string;
}

export interface HubFileNode {
  name: string;
  path: string;
  type: 'file' | 'directory';
  size: number;
  checksum?: string;
  previewable: boolean;
  children: HubFileNode[];
}

export interface HubFileContent {
  path: string;
  content: string;
  size: number;
  checksum?: string;
  language?: string;
}

export interface HubCatalogParams {
  type?: HubPluginType;
  category?: string;
  tags?: string;
  useCases?: string;
  state?: string;
  trust?: string;
  risk?: string;
  q?: string;
  /** Place updateable and installed plugins before other catalog entries. */
  prioritizeInstalled?: boolean;
  /** The plugin rules (ignored where they are off): personal plugins, levels, ownership, an admin's subject. */
  includeLocal?: boolean;
  access?: string;
  ownership?: string;
  subject?: string;
  sort?: 'state' | 'level';
  order?: 'asc' | 'desc';
}

export interface HubCatalogPageParams extends HubCatalogParams {
  offset?: number;
  limit?: number;
}

export interface HubCatalogFacets {
  type: Record<string, number>;
  category: Record<string, number>;
  tags: Record<string, number>;
  useCases: Record<string, number>;
  state: Record<string, number>;
  trust: Record<string, number>;
  riskLevel: Record<string, number>;
  /** The plugin rules' levels (view / use / edit …); empty when the rules are off. */
  access?: Record<string, number>;
  /** Admins: how many plugins name each subject (all, role:…, group:…, none). */
  subjects?: Record<string, number>;
  /** The plugin rules' ownership (official / personal). */
  ownership?: Record<string, number>;
}

export interface HubCatalogPageResponse {
  items: HubCatalogEntry[];
  total: number;
  offset: number;
  limit: number;
  facets: HubCatalogFacets;
}

export interface HubSceneSuite {
  id: string;
  name: string;
  nameCn?: string | null;
  description: string;
  descriptionCn?: string | null;
  version: string;
  installedVersion?: string | null;
  /** `oss` for the open product's own suites; an extension may name others. */
  edition: string;
  state: HubPluginState;
  workspaceId?: string | null;
  workspaceTitle?: string | null;
  workspaceRoute?: string | null;
  workspaceEnabled?: boolean | null;
  /** Installed / latest version of the suite's page package (can lag behind the suite). */
  workspaceVersion?: string | null;
  workspaceLatestVersion?: string | null;
  /** Set by an extension's hub access policy: a locked suite is listed but does not install. */
  locked?: boolean | null;
  /** The policy's own reason, handed to its `sceneSuites.lockedAction` component. */
  lockReason?: string | null;
  /** What the policy knows about the suite, for its own components on the page. */
  annotations?: Record<string, unknown>;
  /** Shipped with this version (builtin) or added in this deployment (custom, set by the extension that adds it). */
  origin?: 'builtin' | 'custom';
  /** builtin; custom: enterprise (everyone sees it) or private (only who added it). */
  visibility?: 'builtin' | 'enterprise' | 'private';
  ownerName?: string | null;
  /** A custom scene the extension that added it can delete (卸载并删除); set by that extension. */
  deletable?: boolean;
  tags?: string[];
  useCases?: string[];
  trust?: string;
  /** Business category the SOC menu files the scene under. */
  category?: string;
  categoryEn?: string | null;
  icon?: string | null;
  /** Place among the built-in scenes (the package order). */
  packageOrder?: number;
  /** comingSoon: listed as a preview, not clickable, nothing to install. */
  availability?: 'available' | 'comingSoon';
  /** Part types, e.g. ["Skill", "Workflow", "WebUI"]. */
  composition?: string[];
  hasWebui?: boolean;
  installed?: boolean;
  /** null when not installed. */
  enabled?: boolean | null;
  installedAt?: number | null;
  /** top: had a top-level tab before the scene manager (pinned until the user chooses); soc: installed since. */
  navPlacement?: 'top' | 'soc' | null;
  configDeclared?: boolean | null;
  configState?: 'unconfigured' | 'pending' | 'validated' | 'failed' | null;
  /** The saved configuration passed the run check (or the suite predates configuration). */
  configured?: boolean | null;
  /** The current user may install, configure, update, switch and uninstall it. */
  canMaintain?: boolean;
  /** Place of its tab among the scenes the user pinned to the top navigation (0 first); unset when not pinned. */
  pinOrder?: number | null;
}

export interface HubUpdatePlanPage {
  id: string;
  title: string;
  /** Page directory inside the installed package. */
  path: string;
}

export interface HubUpdatePlan {
  type: HubPluginType;
  id: string;
  scope: string;
  token: string;
  requiresConfirmation: boolean;
  items: Array<{
    type: HubPluginType;
    id: string;
    name: string;
    requiresConfirmation: boolean;
    /** WebUI packages: pages admins added, carried into the new release. */
    keepPages?: HubUpdatePlanPage[];
    /** WebUI packages: added pages the release replaces (same page id, or a folder the release uses). */
    replacePages?: HubUpdatePlanPage[];
  }>;
}

/** Code of a stream that ended before the server sent its result (the result is unknown). */
export const HUB_STREAM_INCOMPLETE = 'hub_stream_incomplete';

/** The server's detail of a failed stream request: its message, and the body (e.g. a confirmation plan). */
export class HubStreamError extends Error {
  status: number;
  detail: unknown;

  constructor(message: string, status: number, detail: unknown) {
    super(message);
    this.status = status;
    this.detail = detail;
  }
}

function streamHubOperation(
  path: string,
  body: Record<string, unknown>,
  onProgress: (progress: HubInstallProgressEvent) => void,
): Promise<void> {
  return new Promise((resolve, reject) => {
    fetch(`${getApiBase()}${path}`, {
      method: 'POST',
      credentials: 'include', // secret-guard: allow (fetch option, no secret)
      signal: AbortSignal.timeout(15 * 60_000),
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    })
      .then(async (res) => {
        if (!res.ok || !res.body) {
          const payload: unknown = await res.json().catch(() => null);
          // The service's exception handler sends a route's `detail` under `message` ({ error, message });
          // a structured one (`{ code, message }`) is what tells the caller which refusal it was.
          const body = payload && typeof payload === 'object' ? payload as { detail?: unknown; message?: unknown } : undefined;
          const detail = body?.detail ?? (body?.message && typeof body.message === 'object' ? body.message : undefined);
          reject(new HubStreamError(
            extractServerMessage({ response: { data: payload } }) ?? `HTTP ${res.status}`,
            res.status,
            detail,
          ));
          return;
        }

        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';
        // Only the server's own closing event says the operation finished: a
        // stream that ends without it (connection lost, server restarted) has
        // no known result.
        let completed = false;

        const pump = (): Promise<void> =>
          reader.read().then(({ done, value }) => {
            if (done) {
              if (completed) {
                resolve();
              } else {
                reject(new HubStreamError(
                  'The connection closed before the operation reported its result.',
                  0,
                  { code: HUB_STREAM_INCOMPLETE },
                ));
              }
              return;
            }

            buffer += decoder.decode(value, { stream: true });
            const lines = buffer.split('\n');
            buffer = lines.pop() ?? '';

            for (const line of lines) {
              if (!line.startsWith('data: ')) continue;
              try {
                const progress = JSON.parse(line.slice(6)) as HubInstallProgressEvent;
                onProgress(progress);
                if (progress.event === 'error') {
                  reject(new Error(progress.message || 'Install failed'));
                  return;
                }
                if (progress.event === 'complete') completed = true;
              } catch {
                // Ignore malformed SSE frames.
              }
            }

            return pump();
          });

        pump().catch(reject);
      })
      .catch(reject);
  });
}

export const hubAPI = {
  sceneSuites: () => client.get<HubSceneSuite[]>('/api/hub/scene-suites'),

  catalog: (params?: HubCatalogParams) =>
    client.get<HubCatalogEntry[]>('/api/hub/catalog', { params }),

  catalogPage: (params?: HubCatalogPageParams) =>
    client.get<HubCatalogPageResponse>('/api/hub/catalog', { params }),

  categories: (params?: { includeCounts?: boolean }) =>
    client.get('/api/hub/categories', {
      params: params ? { include_counts: params.includeCounts } : undefined,
    }),

  get: (type: HubPluginType, id: string) =>
    client.get<HubManifest>(`/api/hub/plugins/${type}/${id}`),

  files: (type: HubPluginType, id: string) =>
    client.get<HubFileNode>(`/api/hub/plugins/${type}/${id}/files`),

  fileContent: (type: HubPluginType, id: string, path: string) =>
    client.get<HubFileContent>(`/api/hub/plugins/${type}/${id}/files/content`, { params: { path } }),

  install: (type: HubPluginType, id: string, scope = 'global', access?: HubInstallAccess) =>
    client.post(`/api/hub/plugins/${type}/${id}/install`, { scope, ...(access ?? {}) }),

  installStream: (
    type: HubPluginType,
    id: string,
    onProgress: (progress: HubInstallProgressEvent) => void,
    scope = 'global',
    access?: HubInstallAccess,
  ): Promise<void> => streamHubOperation(`/api/hub/plugins/${type}/${id}/install/stream`, { scope, ...(access ?? {}) }, onProgress),

  /** A scene suite's update with per-part progress; a protected change needs its confirmation token. */
  updateStream: (
    type: HubPluginType,
    id: string,
    onProgress: (progress: HubInstallProgressEvent) => void,
    confirmation?: { confirmationToken: string; confirmChanges: boolean },
    scope = 'global',
  ): Promise<void> => streamHubOperation(
    `/api/hub/plugins/${type}/${id}/update/stream`,
    { scope, ...(confirmation ?? {}) },
    onProgress,
  ),

  previewUpdate: (type: HubPluginType, id: string, scope = 'global') =>
    client.post<HubUpdatePlan>(`/api/hub/plugins/${type}/${id}/update/preview`, { scope }),

  update: (type: HubPluginType, id: string, scope = 'global', confirmation?: { confirmationToken: string; confirmChanges: boolean }) =>
    client.post<{ backupPath?: string | null }>(`/api/hub/plugins/${type}/${id}/update`, { scope, ...confirmation }),

  uninstall: (type: HubPluginType, id: string) =>
    client.delete(`/api/hub/plugins/${type}/${id}`),

  refresh: () =>
    client.post('/api/hub/refresh'),
};
