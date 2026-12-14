import type { HubSceneSuite } from '@/api/hub';
import type { SceneGroups } from '@/api/sceneSuites';

/**
 * What the scene manager shows about a suite, derived from its listing entry:
 * which badges, which main action, whether it opens, how it is filtered and
 * ordered. Pure functions, shared by the cards, the table and their tests.
 */

export type SourceFilter = 'all' | 'builtin' | 'custom';
export type InstallFilter = 'installed' | 'notInstalled';
export type EnableFilter = 'enabled' | 'disabled';
/** 'all', 'ungrouped' or a group id. */
export type GroupSelection = string;

export interface SceneFilters {
  query: string;
  source: SourceFilter;
  group: GroupSelection;
  install: InstallFilter[];
  enable: EnableFilter[];
}

export const DEFAULT_FILTERS: SceneFilters = { query: '', source: 'all', group: 'all', install: [], enable: [] };
export const PAGE_SIZE_OPTIONS = [12, 24, 48] as const;

/** uninstallDelete: 卸载并删除 (uninstall, then delete); delete: a custom scene that is not installed. */
export type OperationKind = 'install' | 'update' | 'uninstall' | 'uninstallDelete' | 'delete';

/** The operations that take a scene away (no part list, a retry only after a failure). */
export function isRemoval(kind: OperationKind): boolean {
  return kind === 'uninstall' || kind === 'uninstallDelete' || kind === 'delete';
}

/** The badge (and dock status) key of a running operation. */
export function runningKey(kind: OperationKind): 'installing' | 'updating' | 'uninstalling' | 'deleting' {
  if (kind === 'install') return 'installing';
  if (kind === 'update') return 'updating';
  return kind === 'delete' ? 'deleting' : 'uninstalling';
}

/** A custom scene its extension can delete (卸载并删除, or 删除 when it is not installed). */
export function isDeletable(suite: HubSceneSuite): boolean {
  return suite.origin === 'custom' && suite.deletable === true;
}

export interface RunningOperation {
  suiteId: string;
  kind: OperationKind;
  status: 'running' | 'success' | 'failed' | 'cancelled';
}

const INSTALLED_STATES = new Set(['installed', 'partial', 'updateAvailable', 'localOnly', 'broken']);

export function isInstalled(suite: HubSceneSuite): boolean {
  return suite.installed ?? INSTALLED_STATES.has(suite.state);
}

/** A preview of a scene still to launch: listed, never opened. An installed one keeps working. */
export function isComingSoon(suite: HubSceneSuite): boolean {
  return suite.availability === 'comingSoon' && !isInstalled(suite);
}

export function isCustom(suite: HubSceneSuite): boolean {
  return suite.origin === 'custom';
}

/** Locked by a hub access policy: 'edition' (Pro not granted) or 'license' (the suite's own licence). */
export function lockKind(suite: HubSceneSuite): 'edition' | 'license' | 'other' | null {
  if (!suite.locked) return null;
  if (suite.lockReason === 'edition') return 'edition';
  if (suite.lockReason === 'license') return 'license';
  return 'other';
}

/** Whether the card or row opens the detail drawer. */
export function canOpenDetail(suite: HubSceneSuite): boolean {
  return !isComingSoon(suite) && !suite.locked;
}

export function isEnabled(suite: HubSceneSuite): boolean {
  return isInstalled(suite) && suite.enabled !== false;
}

export function needsConfiguration(suite: HubSceneSuite): boolean {
  return isInstalled(suite) && suite.configured === false;
}

/** A version's numbers (digit runs without leading zeros), compared as the catalog compares them
 * (flocks.hub.catalog._version_tuple); kept as text, so a long run loses nothing. */
function versionNumbers(value: string): string[] {
  const parts = value.match(/\d+/g);
  return parts ? parts.map((part) => part.replace(/^0+(?=\d)/, '')) : ['0'];
}

function compareNumber(a: string, b: string): number {
  if (a.length !== b.length) return a.length - b.length;
  return a < b ? -1 : a > b ? 1 : 0;
}

function isOlderVersion(installed: string, latest: string): boolean {
  const a = versionNumbers(installed);
  const b = versionNumbers(latest);
  for (let index = 0; index < Math.min(a.length, b.length); index += 1) {
    const order = compareNumber(a[index], b[index]);
    if (order !== 0) return order < 0;
  }
  return a.length < b.length;
}

export function isUpdatable(suite: HubSceneSuite): boolean {
  if (!isInstalled(suite) || isComingSoon(suite)) return false;
  if (suite.state === 'updateAvailable') return true;
  // Incomplete next to a newer version (one that adds parts leaves the installed copy so): the
  // update puts that version in place, parts and all, and only the version page takes the
  // configuration it adds (补全安装 refuses until that is filled in).
  return suite.state === 'partial' && Boolean(suite.installedVersion)
    && isOlderVersion(suite.installedVersion as string, suite.version);
}

export function displayName(suite: HubSceneSuite, zh: boolean): string {
  return zh && suite.nameCn ? suite.nameCn : suite.name;
}

export function displayDescription(suite: HubSceneSuite, zh: boolean): string {
  return zh && suite.descriptionCn ? suite.descriptionCn : suite.description;
}

export function matchesQuery(suite: HubSceneSuite, query: string): boolean {
  const needle = query.trim().toLowerCase();
  if (!needle) return true;
  return [suite.name, suite.nameCn, suite.description, suite.descriptionCn, suite.id]
    .some((value) => (value ?? '').toLowerCase().includes(needle));
}

function matchesInstall(suite: HubSceneSuite, wanted: InstallFilter[]): boolean {
  if (wanted.length === 0) return true;
  return wanted.some((item) => (item === 'installed'
    ? isInstalled(suite)
    // 未安装 is only an open scene not installed yet: a preview is neither.
    : !isInstalled(suite) && !isComingSoon(suite)));
}

function matchesEnable(suite: HubSceneSuite, wanted: EnableFilter[]): boolean {
  if (wanted.length === 0) return true;
  if (!isInstalled(suite)) return false;
  return wanted.some((item) => (item === 'enabled' ? suite.enabled !== false : suite.enabled === false));
}

export function matchesGroup(suite: HubSceneSuite, group: GroupSelection, groups: SceneGroups): boolean {
  if (group === 'all') return true;
  const member = groups.members[suite.id];
  const known = member && groups.groups.some((item) => item.id === member);
  if (group === 'ungrouped') return !known;
  return member === group;
}

export function matchesSource(suite: HubSceneSuite, source: SourceFilter): boolean {
  if (source === 'all') return true;
  return source === 'custom' ? isCustom(suite) : !isCustom(suite);
}

/** Filters first, ordering second (pagination comes last, see `pageOf`). */
export function filterScenes(suites: HubSceneSuite[], filters: SceneFilters, groups: SceneGroups): HubSceneSuite[] {
  return sortScenes(suites.filter((suite) => (
    matchesSource(suite, filters.source)
    && matchesGroup(suite, filters.group, groups)
    && matchesQuery(suite, filters.query)
    && matchesInstall(suite, filters.install)
    && matchesEnable(suite, filters.enable)
  )));
}

/**
 * Built-in scenes first, in the order their package lists them (state and
 * use never move them); then custom ones, the most recently installed first,
 * and those not installed after them in their catalog order.
 */
export function sortScenes(suites: HubSceneSuite[]): HubSceneSuite[] {
  return suites
    .map((suite, index) => ({ suite, index }))
    .sort((left, right) => {
      const a = left.suite;
      const b = right.suite;
      const aCustom = isCustom(a) ? 1 : 0;
      const bCustom = isCustom(b) ? 1 : 0;
      if (aCustom !== bCustom) return aCustom - bCustom;
      if (!aCustom) {
        const order = (a.packageOrder ?? 0) - (b.packageOrder ?? 0);
        return order !== 0 ? order : left.index - right.index;
      }
      const aTime = isInstalled(a) && a.installedAt ? a.installedAt : null;
      const bTime = isInstalled(b) && b.installedAt ? b.installedAt : null;
      if (aTime !== null && bTime !== null && aTime !== bTime) return bTime - aTime;
      if (aTime !== null && bTime === null) return -1;
      if (aTime === null && bTime !== null) return 1;
      const order = (a.packageOrder ?? 0) - (b.packageOrder ?? 0);
      return order !== 0 ? order : left.index - right.index;
    })
    .map(({ suite }) => suite);
}

export function pageCount(total: number, pageSize: number): number {
  return Math.max(1, Math.ceil(total / pageSize));
}

export function pageOf<T>(items: T[], page: number, pageSize: number): T[] {
  const safePage = Math.min(Math.max(1, page), pageCount(items.length, pageSize));
  return items.slice((safePage - 1) * pageSize, safePage * pageSize);
}

export function sourceCounts(suites: HubSceneSuite[]): Record<SourceFilter, number> {
  const custom = suites.filter(isCustom).length;
  return { all: suites.length, builtin: suites.length - custom, custom };
}

export function groupCounts(suites: HubSceneSuite[], groups: SceneGroups): { all: number; ungrouped: number; byGroup: Record<string, number> } {
  const byGroup: Record<string, number> = Object.fromEntries(groups.groups.map((group) => [group.id, 0]));
  let ungrouped = 0;
  for (const suite of suites) {
    const member = groups.members[suite.id];
    if (member && member in byGroup) byGroup[member] += 1;
    else ungrouped += 1;
  }
  return { all: suites.length, ungrouped, byGroup };
}

export type BadgeTone = 'green' | 'amber' | 'gray' | 'red' | 'blue';
export interface SceneBadge {
  key: string;
  tone: BadgeTone;
}

/** The badges at the top right of a card, most important first. */
export function statusBadges(suite: HubSceneSuite, running: RunningOperation | null): SceneBadge[] {
  if (isComingSoon(suite)) return [{ key: 'comingSoon', tone: 'gray' }];
  const lock = lockKind(suite);
  if (lock) return [{ key: lock === 'edition' ? 'proRequired' : 'unlicensed', tone: 'gray' }];
  const badges: SceneBadge[] = [];
  if (running?.status === 'running') {
    badges.push({ key: runningKey(running.kind), tone: 'blue' });
  } else if (!isInstalled(suite)) {
    badges.push({ key: 'notInstalled', tone: 'gray' });
  } else if (suite.state === 'partial') {
    badges.push({ key: 'partial', tone: 'amber' });
  } else if (suite.state === 'broken') {
    badges.push({ key: 'broken', tone: 'red' });
  } else {
    badges.push(suite.enabled === false ? { key: 'disabled', tone: 'gray' } : { key: 'enabled', tone: 'green' });
  }
  if (isInstalled(suite) && suite.configured === false) {
    badges.push(suite.configState === 'failed' ? { key: 'checkFailed', tone: 'amber' } : { key: 'needsConfig', tone: 'amber' });
  }
  if (isUpdatable(suite)) badges.push({ key: 'updatable', tone: 'amber' });
  return badges;
}

export type PrimaryAction =
  | 'none'
  | 'applyPro'
  | 'applyLicence'
  | 'locked'
  | 'viewProgress'
  | 'install'
  | 'completeInstall'
  | 'configure';

/** The main button at the bottom right of a card (the table's row action). */
export function primaryAction(suite: HubSceneSuite, running: RunningOperation | null): PrimaryAction {
  if (isComingSoon(suite)) return 'none';
  const lock = lockKind(suite);
  if (lock === 'edition') return 'applyPro';
  if (lock === 'license') return 'applyLicence';
  if (lock === 'other') return 'locked';
  if (running?.status === 'running') return 'viewProgress';
  if (!isInstalled(suite)) return 'install';
  if (suite.state === 'partial') return 'completeInstall';
  if (suite.configured === false) return 'configure';
  return 'none';
}

/** Pinned: the scene has a tab of its own in the top navigation. */
export function isPinned(suite: HubSceneSuite): boolean {
  return typeof suite.pinOrder === 'number';
}

/** Whether the scene can be pinned: a tab shows a scene's own pages, which only an installed scene with a WebUI has. */
export function canPin(suite: HubSceneSuite): boolean {
  return isInstalled(suite) && Boolean(suite.hasWebui && suite.workspaceId) && !isComingSoon(suite) && !suite.locked;
}

/** Its tab would show now: switched on and configured (a pinned scene that is not keeps its pin, without a tab). */
export function opensInTab(suite: HubSceneSuite): boolean {
  return canPin(suite) && suite.enabled !== false && suite.configured !== false;
}

/**
 * Which icons the card and list row offer. An uninstalled custom scene can offer 删除.
 */
export function cardIcons(
  suite: HubSceneSuite,
  running: RunningOperation | null,
): { uninstall: boolean; remove: boolean; group: boolean; edit: boolean } {
  if (isComingSoon(suite)) return { uninstall: false, remove: false, group: false, edit: false };
  const installed = isInstalled(suite) && !suite.locked;
  return {
    uninstall: installed,
    remove: !isInstalled(suite) && !suite.locked && isDeletable(suite),
    group: true,
    edit: installed && suite.configured === true && running?.status !== 'running',
  };
}

/** The business categories of the scene management menu: installed, switched-on scenes the user may use. */
export function sceneCategories(suites: HubSceneSuite[], uncategorized: string): Array<{ name: string; suites: HubSceneSuite[] }> {
  const visible = sortScenes(suites.filter((suite) => (
    isInstalled(suite) && suite.enabled !== false && !suite.locked && !isComingSoon(suite)
  )));
  const groups = new Map<string, HubSceneSuite[]>();
  for (const suite of visible) {
    const name = suite.category?.trim() || uncategorized;
    const list = groups.get(name) ?? [];
    list.push(suite);
    groups.set(name, list);
  }
  return [...groups.entries()]
    .sort(([left], [right]) => {
      if (left === right) return 0;
      if (left === uncategorized) return 1;
      if (right === uncategorized) return -1;
      return 0;
    })
    .map(([name, list]) => ({ name, suites: list }));
}
