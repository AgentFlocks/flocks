import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { adoptStandaloneScene, standaloneSceneHref, standaloneSceneOfTab } from './standaloneScene';

vi.mock('@ext/registry', () => ({ default: { routes: [], navItems: [], settingsSections: [], slots: [], i18n: {} } }));

const address = () => `${window.location.pathname}${window.location.search}${window.location.hash}`;

describe('a scene opened in a browser tab of its own', () => {
  beforeEach(() => {
    sessionStorage.clear();
    window.history.replaceState(null, '', '/');
  });
  afterEach(() => {
    vi.restoreAllMocks();
    window.history.replaceState(null, '', '/');
  });

  it("marks the scene's address", () => {
    expect(standaloneSceneHref('/contracts/webui/workspaces/soc_ui')).toBe('/contracts/webui/workspaces/soc_ui?standalone=1');
    expect(standaloneSceneHref('/contracts/webui/workspaces/soc_ui/soc-cases?id=7')).toBe('/contracts/webui/workspaces/soc_ui/soc-cases?id=7&standalone=1');
  });

  it('remembers the scene for the tab and goes on at the address without the mark', () => {
    expect(standaloneSceneOfTab()).toBeNull();
    window.history.replaceState({ kept: true }, '', standaloneSceneHref('/contracts/webui/workspaces/soc_ui'));
    adoptStandaloneScene();
    expect(standaloneSceneOfTab()).toBe('soc_ui');
    expect(address()).toBe('/contracts/webui/workspaces/soc_ui');
    expect(window.history.state).toEqual({ kept: true });
  });

  it('keeps the rest of the address', () => {
    window.history.replaceState(null, '', '/contracts/webui/workspaces/soc_ui/soc-cases?id=7&standalone=1#top');
    adoptStandaloneScene();
    expect(standaloneSceneOfTab()).toBe('soc_ui');
    expect(address()).toBe('/contracts/webui/workspaces/soc_ui/soc-cases?id=7#top');
  });

  it('stays the tab of its scene on a reload or any later address without the mark', () => {
    window.history.replaceState(null, '', standaloneSceneHref('/contracts/webui/workspaces/soc_ui'));
    adoptStandaloneScene();
    window.history.replaceState(null, '', '/workflows/w1?from=soc');
    adoptStandaloneScene();
    expect(standaloneSceneOfTab()).toBe('soc_ui');
    expect(address()).toBe('/workflows/w1?from=soc');
  });

  it('becomes the tab of another scene opened in it the same way', () => {
    window.history.replaceState(null, '', standaloneSceneHref('/contracts/webui/workspaces/soc_ui'));
    adoptStandaloneScene();
    window.history.replaceState(null, '', standaloneSceneHref('/contracts/webui/workspaces/code_audit_ui'));
    adoptStandaloneScene();
    expect(standaloneSceneOfTab()).toBe('code_audit_ui');
  });

  it('ignores the mark anywhere but on a scene workspace, or with another value', () => {
    for (const marked of ['/tasks?standalone=1', '/contracts/webui/dash-1?standalone=1', '/contracts/webui/workspaces/soc_ui?standalone=0']) {
      window.history.replaceState(null, '', marked);
      adoptStandaloneScene();
      expect(standaloneSceneOfTab()).toBeNull();
      expect(address()).toBe(marked);
    }
  });

  it('shows the scene the usual way, at its own address, when the tab cannot remember it', () => {
    // Whichever implementation the test environment gives the tab's storage.
    const storage = Object.getPrototypeOf(window.sessionStorage) as Storage;
    const setItem = vi.spyOn(storage, 'setItem').mockImplementation(() => { throw new Error('denied'); });
    window.history.replaceState(null, '', standaloneSceneHref('/contracts/webui/workspaces/soc_ui'));
    adoptStandaloneScene();
    expect(setItem).toHaveBeenCalledWith('flocks_layout_standalone_scene', 'soc_ui');
    expect(standaloneSceneOfTab()).toBeNull();
    expect(address()).toBe('/contracts/webui/workspaces/soc_ui');
    setItem.mockRestore();
    window.sessionStorage.setItem('flocks_layout_standalone_scene', 'soc_ui');
    vi.spyOn(storage, 'getItem').mockImplementation(() => { throw new Error('denied'); });
    expect(standaloneSceneOfTab()).toBeNull();
  });
});
