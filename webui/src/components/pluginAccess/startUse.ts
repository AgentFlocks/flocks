import type { TFunction } from 'i18next';
import client from '@/api/client';
import { writeChatDraft } from '@/utils/chatDraft';

export interface UsablePlugin {
  type: string;
  /** The runtime id (what Rex calls it by). */
  id: string;
  name: string;
}

const inFlight = new Map<string, Promise<string>>();

/**
 * 去使用: a new Rex conversation with a request naming the plugin waiting in
 * its message box (nothing is sent). One click is one conversation: a second
 * click while the first is still opening waits for the same one. Resolves
 * with the route opened.
 */
export function startPluginUse(
  plugin: UsablePlugin,
  t: TFunction,
  navigate: (to: string) => void,
): Promise<string> {
  const key = `${plugin.type}:${plugin.id}`;
  const running = inFlight.get(key);
  if (running) return running;
  const task = (async () => {
    const created = await client.post('/api/session', { title: plugin.name, category: 'user' });
    const sessionId: string = created.data.id;
    writeChatDraft(sessionId, t(`use.prompt.${plugin.type}`, { name: plugin.name, id: plugin.id, defaultValue: `${plugin.name}（${plugin.id}）：` }));
    const route = `/sessions/${sessionId}`;
    navigate(route);
    return route;
  })();
  inFlight.set(key, task);
  void task.finally(() => inFlight.delete(key)).catch(() => undefined);
  return task;
}
