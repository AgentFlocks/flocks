/**
 * An in-memory stand-in for `/api/plugin-groups` (flocks/plugin/groups.py), for page and
 * component tests: the same answers, take-in rule and refusals, without a server.
 *
 *   vi.mock('@/api/pluginGroups', async (importOriginal) => {
 *     const { pluginGroupsFake } = await import('@/test/mocks/pluginGroups');
 *     return { ...(await importOriginal<typeof import('@/api/pluginGroups')>()), pluginGroupAPI: pluginGroupsFake.api };
 *   });
 */
import type { PluginGroupList, PluginGroupScope } from '@/api/pluginGroups';

const ADMIN_ONLY: readonly PluginGroupScope[] = ['agent', 'tool', 'mcp', 'api'];

type Operation = 'get' | 'create' | 'rename' | 'remove' | 'reorder' | 'keep';

/** A failed request as axios hands it over, with the body the server's exception handlers write. */
function refusal(status: number, code: string, message: string, error = 'HTTPException'): Error {
  return Object.assign(new Error(`Request failed with status code ${status}`), {
    response: { status, data: { error, message: code ? { code, message } : message } },
  });
}

/** `groups` with the names of `layout` it lacks after them, in the page's order. */
function takeIn(groups: string[], layout: string[]): string[] {
  return [...groups, ...layout.filter((name) => !groups.includes(name))];
}

function createPluginGroupsFake() {
  const lists = new Map<PluginGroupScope, string[]>();
  const failures = new Map<Operation, Error>();
  const calls: Array<{ op: Operation; scope: PluginGroupScope; args: unknown[] }> = [];
  const state = { role: 'admin', unavailable: false };

  const answer = (scope: PluginGroupScope): { data: PluginGroupList } => ({
    data: {
      scope,
      groups: [...(lists.get(scope) ?? [])],
      stored: lists.has(scope),
      editable: state.role === 'admin' || !ADMIN_ONLY.includes(scope),
    },
  });
  const change = async (op: Operation, scope: PluginGroupScope, args: unknown[], apply: (groups: string[]) => string[]) => {
    calls.push({ op, scope, args });
    const failure = failures.get(op);
    if (failure) { failures.delete(op); throw failure; }
    if (state.unavailable) throw refusal(404, '', 'Not Found');
    if (state.role !== 'admin' && ADMIN_ONLY.includes(scope)) throw refusal(403, '', '仅管理员可执行该操作');
    lists.set(scope, apply(lists.get(scope) ?? []));
    return answer(scope);
  };
  const exists = () => refusal(409, 'plugin_group_exists', '已有同名分组，请使用其他名称。');

  const api = {
    get: async (scope: PluginGroupScope) => {
      calls.push({ op: 'get', scope, args: [] });
      const failure = failures.get('get');
      if (failure) { failures.delete('get'); throw failure; }
      if (state.unavailable) throw refusal(404, '', 'Not Found');
      return answer(scope);
    },
    create: (scope: PluginGroupScope, name: string, layout: string[]) => change('create', scope, [name, layout], (groups) => {
      const next = takeIn(groups, layout);
      if (next.includes(name)) throw exists();
      return [...next, name];
    }),
    rename: (scope: PluginGroupScope, from: string, to: string, layout: string[]) => change('rename', scope, [from, to, layout], (groups) => {
      const next = takeIn(groups, layout);
      if (to !== from && next.includes(to)) throw exists();
      if (next.includes(from)) next[next.indexOf(from)] = to;
      else if (!next.includes(to)) next.push(to);
      return next;
    }),
    remove: (scope: PluginGroupScope, name: string, layout: string[]) => change('remove', scope, [name, layout],
      (groups) => takeIn(groups, layout).filter((group) => group !== name)),
    reorder: (scope: PluginGroupScope, order: string[], layout: string[]) => change('reorder', scope, [order, layout], (groups) => {
      const known = takeIn(groups, layout);
      const placed = order.filter((group) => known.includes(group));
      return [...placed, ...known.filter((group) => !placed.includes(group))];
    }),
    keep: (scope: PluginGroupScope, layout: string[]) => change('keep', scope, [layout], (groups) => takeIn(groups, layout)),
  };

  return {
    api,
    lists,
    calls,
    state,
    /** The next call of `op` fails with `error` (once). */
    failNext(op: Operation, error: Error = refusal(500, '', 'Internal server error', 'InternalServerError')) { failures.set(op, error); },
    reset() {
      lists.clear();
      failures.clear();
      calls.length = 0;
      state.role = 'admin';
      state.unavailable = false;
    },
  };
}

export const pluginGroupsFake = createPluginGroupsFake();
