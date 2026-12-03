import client from '@/api/client';
import type { HubSceneSuite } from '@/api/hub';
import { sceneSuitesAPI } from '@/api/sceneSuites';

const inFlight = new Map<string, Promise<string>>();

/** Router state of a session 立即使用 opened: its page offers 开始使用场景 until the first message. */
export interface SceneUseState {
  sceneUse: { suiteId: string; name: string; sessionId: string };
}

export function sceneUseState(state: unknown, sessionId: string | null | undefined): SceneUseState['sceneUse'] | null {
  const sceneUse = (state as Partial<SceneUseState> | null)?.sceneUse;
  return sceneUse && sessionId && sceneUse.sessionId === sessionId ? sceneUse : null;
}

/** The request 开始使用场景 fills in (requirements doc §6.2: goal and inputs first, a clear yes before any task). */
export function sceneStartPrompt(name: string): string {
  return `开始使用「${name}」：请先说明需要我提供的业务目标和场景输入，核对范围与运行条件，我明确确认后再启动任务。`;
}

/**
 * 立即使用: the scene's workspace, or a new Rex session that references the
 * scene's installed version. One click is one intent: a second click while
 * the first is still creating the session waits for the same session.
 * Resolves with the route opened.
 */
export function openSceneForUse(
  suite: Pick<HubSceneSuite, 'id'>,
  navigate: (to: string, options?: { state?: unknown }) => void,
): Promise<string> {
  const running = inFlight.get(suite.id);
  if (running) return running;
  const task = (async () => {
    const { data } = await sceneSuitesAPI.use(suite.id);
    if (data.kind === 'webui' && data.route) {
      navigate(data.route);
      return data.route;
    }
    const created = await client.post('/api/session', { title: data.title || suite.id, category: 'user' });
    const sessionId: string = created.data.id;
    if (data.context) {
      // Hidden context (noReply): the conversation starts with what the user sends.
      await client.post(`/api/session/${sessionId}/message`, { parts: [{ type: 'text', text: data.context }], noReply: true });
    }
    await sceneSuitesAPI.attachSession(suite.id, sessionId);
    const route = `/sessions/${sessionId}`;
    const state: SceneUseState = { sceneUse: { suiteId: suite.id, name: data.name || data.title || suite.id, sessionId } };
    navigate(route, { state });
    return route;
  })();
  inFlight.set(suite.id, task);
  void task.finally(() => inFlight.delete(suite.id)).catch(() => undefined);
  return task;
}
