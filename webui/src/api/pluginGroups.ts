import client from './client';

/** The pages that keep their own list of groups (flocks/plugin/groups.py SCOPES). */
export type PluginGroupScope = 'agent' | 'skill' | 'workflow' | 'tool' | 'mcp' | 'api' | 'device';

/** A page's groups in the order it shows them; `stored` is false until it was first changed. */
export interface PluginGroupList {
  scope: PluginGroupScope;
  groups: string[];
  stored: boolean;
  /** Whether the signed-in user may change it (whoever may set the page's items' groups). */
  editable: boolean;
}

/** A list as the server answered it, or null when the answer is not one (an older server). */
export function asPluginGroupList(data: unknown): PluginGroupList | null {
  const list = data as Partial<PluginGroupList> | null | undefined;
  if (!list || !Array.isArray(list.groups) || !list.groups.every((name) => typeof name === 'string')) return null;
  return { scope: list.scope as PluginGroupScope, groups: list.groups, stored: list.stored === true, editable: list.editable === true };
}

/**
 * Every change sends `layout`, the groups the page's items show in its order, so
 * groups that only its items named so far are kept from then on. Never names the
 * page has only from the list: a page showing an older list would bring back a
 * group deleted or renamed elsewhere.
 */
export const pluginGroupAPI = {
  get: (scope: PluginGroupScope) =>
    client.get<PluginGroupList>(`/api/plugin-groups/${scope}`),

  create: (scope: PluginGroupScope, name: string, layout: string[]) =>
    client.post<PluginGroupList>(`/api/plugin-groups/${scope}/groups`, { name, layout }),

  rename: (scope: PluginGroupScope, from: string, to: string, layout: string[]) =>
    client.post<PluginGroupList>(`/api/plugin-groups/${scope}/rename`, { from, to, layout }),

  remove: (scope: PluginGroupScope, name: string, layout: string[]) =>
    client.post<PluginGroupList>(`/api/plugin-groups/${scope}/delete`, { name, layout }),

  reorder: (scope: PluginGroupScope, groups: string[], layout: string[]) =>
    client.put<PluginGroupList>(`/api/plugin-groups/${scope}/order`, { groups, layout }),

  keep: (scope: PluginGroupScope, layout: string[]) =>
    client.post<PluginGroupList>(`/api/plugin-groups/${scope}/keep`, { layout }),
};
