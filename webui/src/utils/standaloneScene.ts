import { workspaceIdFromPath } from '@/utils/navPartitions';

/**
 * A scene opened on its own: a browser tab that shows one scene with the
 * scene's own sidebar, as the tab of a pinned scene does, and without the
 * module tabs of the top navigation.
 *
 * The tab is opened at the scene's address with a mark on it. It then remembers
 * its scene for as long as it lives (session storage is kept per browser tab),
 * so the scene's own links, a reload and a sign-in on the way all keep it.
 */
const STANDALONE_MARK = 'standalone';
const STANDALONE_SCENE_KEY = 'flocks_layout_standalone_scene';

/** The address that opens the scene workspace at `route` in a tab of its own. */
export function standaloneSceneHref(route: string): string {
  return `${route}${route.includes('?') ? '&' : '?'}${STANDALONE_MARK}=1`;
}

/**
 * Run once, before the app renders. A tab opened through `standaloneSceneHref`
 * remembers its scene and goes on at the scene's own address, so nothing the
 * app keeps or links (open tabs, the page to return to after signing in)
 * carries the mark into another tab.
 */
export function adoptStandaloneScene(): void {
  const url = new URL(window.location.href);
  if (url.searchParams.get(STANDALONE_MARK) !== '1') return;
  const sceneId = workspaceIdFromPath(url.pathname);
  if (!sceneId) return;
  try {
    window.sessionStorage.setItem(STANDALONE_SCENE_KEY, sceneId);
  } catch {
    // Without session storage the tab shows the scene the usual way.
  }
  url.searchParams.delete(STANDALONE_MARK);
  window.history.replaceState(window.history.state, '', `${url.pathname}${url.search}${url.hash}`);
}

/** The scene workspace this browser tab was opened for, else null. */
export function standaloneSceneOfTab(): string | null {
  try {
    return window.sessionStorage.getItem(STANDALONE_SCENE_KEY) || null;
  } catch {
    return null;
  }
}
