import { StrictMode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, useLocation, useNavigate } from 'react-router-dom';
import { useEffect } from 'react';
import { PaneActiveContext } from '@/components/layout/PaneActiveContext';
import { LayoutAccountSlotContext } from '@/components/layout/LayoutAccountSlot';
import SceneSuitesPage from './index';
import { __resetSceneSuiteUpdatesForTesting } from '@/hooks/useSceneSuiteUpdates';
import { __resetExtensionSlotCacheForTesting } from '@/components/extensions/ExtensionSlot';
import type { HubSceneSuite } from '@/api/hub';

const { hubAPI, sceneSuitesAPI, extensionRegistry, toast, confirm, chatMounts, contractNav } = vi.hoisted(() => ({
  chatMounts: [] as string[],
  // The scene workspaces the navigation lists (useWebUIContractPages).
  contractNav: { workspaces: [] as Array<Record<string, unknown>>, refetch: vi.fn() },
  hubAPI: {
    sceneSuites: vi.fn(),
    installStream: vi.fn(),
    updateStream: vi.fn(),
    update: vi.fn(),
    previewUpdate: vi.fn(),
    uninstall: vi.fn(),
  },
  sceneSuitesAPI: {
    detail: vi.fn(),
    files: vi.fn(),
    fileContent: vi.fn(),
    setEnabled: vi.fn(),
    config: vi.fn(),
    updateCheck: vi.fn(),
    savePrepared: vi.fn(),
    groups: vi.fn(),
    createGroup: vi.fn(),
    renameGroup: vi.fn(),
    reorderGroups: vi.fn(),
    deleteGroup: vi.fn(),
    moveToGroup: vi.fn(),
    use: vi.fn(),
    attachSession: vi.fn(),
    remove: vi.fn(),
    pin: vi.fn(),
    unpin: vi.fn(),
  },
  extensionRegistry: {
    routes: [],
    navItems: [],
    settingsSections: [],
    slots: [] as Array<{ id: string; slot: string; component: (props: { context: Record<string, unknown> }) => JSX.Element | null }>,
    i18n: {},
  },
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
  confirm: vi.fn(),
}));

vi.mock('@/api/hub', () => ({ hubAPI, HubStreamError: class extends Error {} }));
vi.mock('@/api/sceneSuites', () => ({ sceneSuitesAPI }));
vi.mock('@/hooks/useWebUIContractPages', () => ({
  useWebUIContractPages: () => ({ pages: [], workspaces: contractNav.workspaces, loading: false, error: null, refetch: contractNav.refetch }),
}));
vi.mock('@ext/registry', () => ({ __esModule: true, default: extensionRegistry }));
// Like the real provider: every notice changes the context value the page reads.
vi.mock('@/components/common/Toast', async () => {
  const { useState } = await import('react');
  return {
    useToast: () => {
      const [, setCount] = useState(0);
      const notify = (kind: 'success' | 'error' | 'warning' | 'info') => (...args: unknown[]) => {
        (toast[kind] as (...values: unknown[]) => void)(...args);
        setCount((count) => count + 1);
      };
      return { success: notify('success'), error: notify('error'), warning: notify('warning'), info: notify('info') };
    },
  };
});
vi.mock('@/components/common/ConfirmDialog', () => ({ useConfirm: () => confirm }));
function ChatProbe({ welcomeContent, composerPrefill }: { welcomeContent?: unknown; composerPrefill?: { text: string } | null }) {
  // Each mount is a new conversation.
  useEffect(() => { chatMounts.push('mount'); }, []);
  return (
    <div data-testid="session-chat">
      {welcomeContent as never}
      <output data-testid="chat-prefill">{composerPrefill?.text}</output>
    </div>
  );
}
vi.mock('@/components/common/SessionChat', () => ({
  __esModule: true,
  default: (props: { welcomeContent?: unknown; composerPrefill?: { text: string } | null }) => <ChatProbe {...props} />,
}));
vi.mock('@/components/common/useRexComposerControls', () => ({
  useRexComposerControls: () => ({ rexAgentName: 'rex', rexModelAuto: false, rexModel: null }),
}));
vi.mock('@/hooks/useSessionChat', () => ({
  useSessionChat: () => ({ sessionId: null, error: null, createAndSend: vi.fn(), retry: vi.fn(), consumePendingOptimisticMessage: vi.fn(), pendingOptimisticMessage: null }),
}));
vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key: string) => key, i18n: { language: 'zh-CN' } }),
}));

function suite(id: string, overrides: Partial<HubSceneSuite> = {}): HubSceneSuite {
  return {
    id,
    name: id,
    nameCn: `${id}-名称`,
    description: `${id} description`,
    descriptionCn: `${id} 说明`,
    version: '1.0.0',
    installedVersion: null,
    edition: 'oss',
    state: 'available',
    origin: 'builtin',
    visibility: 'builtin',
    installed: false,
    enabled: null,
    configured: null,
    composition: ['Skill', 'WebUI'],
    hasWebui: true,
    packageOrder: 100,
    category: '安全运营',
    canMaintain: true,
    availability: 'available',
    ...overrides,
  };
}

const INSTALLED = suite('device-inspection', {
  installed: true, state: 'installed', installedVersion: '1.0.0', enabled: true, configured: true, configState: 'validated', packageOrder: 2,
});
const NEEDS_CONFIG = suite('vuln-exposure', {
  installed: true, state: 'updateAvailable', version: '1.1.0', installedVersion: '1.0.0', enabled: true, configured: false, configState: 'unconfigured', packageOrder: 1,
});
const AVAILABLE = suite('hq-alerts', { packageOrder: 3 });
const LOCKED = suite('asset-management', { locked: true, lockReason: 'license', packageOrder: 4 });
const SOON = suite('intel-impact', { availability: 'comingSoon', packageOrder: 5 });
const CUSTOM_OLD = suite('custom-old', { origin: 'custom', visibility: 'enterprise', installed: true, state: 'installed', installedVersion: '0.2.0', enabled: false, configured: true, installedAt: 1000 });
const CUSTOM_NEW = suite('custom-new', { origin: 'custom', visibility: 'private', installed: true, state: 'installed', installedVersion: '0.3.0', enabled: true, configured: true, installedAt: 5000 });
const CUSTOM_AVAILABLE = suite('custom-available', { origin: 'custom', visibility: 'enterprise' });

const ALL = [CUSTOM_OLD, AVAILABLE, CUSTOM_AVAILABLE, INSTALLED, SOON, CUSTOM_NEW, NEEDS_CONFIG, LOCKED];

function LocationProbe() {
  const location = useLocation();
  const navigate = useNavigate();
  return (
    <>
      <output data-testid="location">{location.pathname}{location.search}</output>
      {/* What a SOC menu link does: open another scene's workbench in the same page. */}
      <button type="button" data-testid="go-other-workbench" onClick={() => navigate('/scenes/suites?scene=device-inspection&tab=workbench&detail=overview')} />
    </>
  );
}

function renderPage(route = '/scenes/suites', { active = true }: { active?: boolean } = {}) {
  return render(
    <MemoryRouter initialEntries={[route]}>
      <LocationProbe />
      <PaneActiveContext.Provider value={active}>
        <SceneSuitesPage />
      </PaneActiveContext.Provider>
    </MemoryRouter>,
  );
}

function card(suiteId: string): HTMLElement {
  const element = document.querySelector(`[data-suite-id="${suiteId}"]`);
  if (!element) throw new Error(`not rendered: ${suiteId}`);
  return element as HTMLElement;
}

function order(): string[] {
  return Array.from(document.querySelectorAll('[data-suite-id]')).map((element) => element.getAttribute('data-suite-id') ?? '');
}

describe('SceneSuitesPage', () => {
  beforeEach(() => {
    vi.resetAllMocks();
    window.localStorage.removeItem('flocks:plugin-view:scene-suites');
    __resetSceneSuiteUpdatesForTesting();
    extensionRegistry.slots = [];
    __resetExtensionSlotCacheForTesting();
    contractNav.workspaces = [];
    hubAPI.sceneSuites.mockResolvedValue({ data: ALL });
    hubAPI.previewUpdate.mockResolvedValue({ data: { scope: 'global', token: 't', requiresConfirmation: false, items: [] } });
    hubAPI.installStream.mockResolvedValue(undefined);
    hubAPI.updateStream.mockResolvedValue(undefined);
    hubAPI.uninstall.mockResolvedValue({});
    sceneSuitesAPI.remove.mockResolvedValue({ data: { deleted: true } });
    sceneSuitesAPI.groups.mockResolvedValue({ data: { groups: [], members: {} } });
    sceneSuitesAPI.setEnabled.mockResolvedValue({ data: {} });
    sceneSuitesAPI.config.mockResolvedValue({ data: { suiteId: 'x', declared: false, fields: [], values: {}, version: 0, missing: [], problems: {}, versions: [] } });
    sceneSuitesAPI.updateCheck.mockResolvedValue({ data: { ok: true, targetVersion: '1.1.0', missing: [], incompatible: {}, prepared: {} } });
    sceneSuitesAPI.detail.mockImplementation(async (id: string) => ({ data: {
      suite: ALL.find((item) => item.id === id),
      tagLabels: { vulnerability: '漏洞' },
      useCaseLabels: {},
      capabilities: [{ type: 'tool', id: 'asset-query', name: '资产查询', optional: false, recognized: true }, { type: 'skill', id: 'helper', optional: false, recognized: false }],
      readme: '# 场景说明\n\n使用方法',
      readmeMissing: false,
      dependencies: { components: [] },
      permissions: { permissions: {} },
      localVersion: '1.1.0',
      installedVersion: '1.0.0',
      sourceLabel: '内置场景',
      versions: [
        { version: '1.1.0', date: '2026-10-30', title: '结果依据优化', changes: ['扩充识别'], status: 'available' },
        { version: '1.0.0', date: '2026-10-15', title: '首个版本', changes: [], status: 'current' },
      ],
      updateRecords: [],
    } }));
    sceneSuitesAPI.files.mockResolvedValue({ data: { name: 'x', path: '', type: 'directory', children: [
      { name: 'README.md', path: 'README.md', type: 'file', previewable: true, children: [] },
      { name: 'manifest.json', path: 'manifest.json', type: 'file', previewable: true, children: [] },
    ] } });
    sceneSuitesAPI.fileContent.mockResolvedValue({ data: { path: 'manifest.json', content: '{"id": "x"}', size: 10 } });
    confirm.mockResolvedValue(true);
  });

  it('lists built-in scenes in package order, then custom ones by install time', async () => {
    renderPage();
    await screen.findByText('vuln-exposure-名称');
    expect(order()).toEqual([
      'vuln-exposure', 'device-inspection', 'hq-alerts', 'asset-management', 'intel-impact',
      'custom-new', 'custom-old', 'custom-available',
    ]);
  });

  it('shows the state badges and the action each state calls for', async () => {
    renderPage();
    await screen.findByText('vuln-exposure-名称');
    expect(within(card('vuln-exposure')).getByText('badge.needsConfig')).toBeInTheDocument();
    expect(within(card('vuln-exposure')).getByText('badge.updatable')).toBeInTheDocument();
    expect(within(card('vuln-exposure')).getByRole('button', { name: 'actions.configure' })).toBeInTheDocument();
    expect(within(card('hq-alerts')).getByRole('button', { name: 'actions.install' })).toBeInTheDocument();
    expect(within(card('hq-alerts')).queryByRole('button', { name: 'actions.uninstall' })).toBeNull();
    // An installed, configured scene: uninstall, group and edit icons, no main button.
    expect(within(card('device-inspection')).getByRole('button', { name: 'actions.uninstall' })).toBeInTheDocument();
    expect(within(card('device-inspection')).getByRole('button', { name: 'actions.editConfig' })).toBeInTheDocument();
    // Locked: the licence action (the extension's, a disabled fallback here) and no switch.
    expect(within(card('asset-management')).getByText('badge.unlicensed')).toBeInTheDocument();
    expect(within(card('asset-management')).getByRole('button', { name: 'actions.applyLicence' })).toBeDisabled();
    expect(within(card('asset-management')).queryByRole('switch')).toBeNull();
    // Coming soon: the preview badge and nothing to do.
    expect(within(card('intel-impact')).getByText('badge.comingSoon')).toBeInTheDocument();
    expect(within(card('intel-impact')).queryAllByRole('button')).toHaveLength(0);
  });

  it("shows a scene's version on its card and row, and leaves what it is made of to the drawer", async () => {
    const view = renderPage();
    await screen.findByText('vuln-exposure-名称');
    const installed = card('device-inspection');
    expect(within(installed).getByText('card.version')).toBeInTheDocument();
    expect(within(installed).getByText('v1.0.0')).toBeInTheDocument();
    expect(within(installed).queryByText('card.composition')).toBeNull();
    expect(within(installed).queryByText('WebUI')).toBeNull();
    view.unmount();
    __resetSceneSuiteUpdatesForTesting();
    window.localStorage.setItem('flocks:plugin-view:scene-suites', 'list');
    try {
      renderPage();
      const table = await screen.findByRole('table');
      expect(within(table).getByRole('columnheader', { name: 'table.version' })).toBeInTheDocument();
      expect(within(table).queryByRole('columnheader', { name: 'table.composition' })).toBeNull();
      expect(within(table).queryByText('Skill')).toBeNull();
      expect(within(table.querySelector('tr[data-suite-id="device-inspection"]') as HTMLElement).getByText('v1.0.0')).toBeInTheDocument();
    } finally {
      window.localStorage.removeItem('flocks:plugin-view:scene-suites');
    }
  });

  it('opens a card in the drawer, but not a locked or coming-soon one', async () => {
    renderPage();
    await userEvent.click(await screen.findByText('asset-management-名称'));
    await userEvent.click(screen.getByText('intel-impact-名称'));
    expect(screen.getByTestId('location').textContent).toBe('/scenes/suites');
    await userEvent.click(screen.getByText('device-inspection-名称'));
    await waitFor(() => expect(screen.getByTestId('location').textContent).toContain('scene=device-inspection'));
    expect(await screen.findByText('资产查询（asset-query）')).toBeInTheDocument();
    expect(screen.getByText('helper')).toBeInTheDocument();
  });

  it('filters by source, install state and switch state, and resets', async () => {
    renderPage();
    await screen.findByText('vuln-exposure-名称');
    await userEvent.click(screen.getByRole('button', { name: /source\.custom/ }));
    expect(order()).toEqual(['custom-new', 'custom-old', 'custom-available']);
    await userEvent.click(screen.getByRole('button', { name: /source\.all/ }));
    await userEvent.click(screen.getByRole('button', { name: /filters\.install/ }));
    await userEvent.click(screen.getByRole('checkbox', { name: 'filters.notInstalled' }));
    // Not installed means open and not installed: neither the preview nor installed scenes.
    expect(order()).toEqual(['hq-alerts', 'asset-management', 'custom-available']);
    await userEvent.click(screen.getByRole('button', { name: 'filters.reset' }));
    await userEvent.click(screen.getByRole('button', { name: /filters\.enable/ }));
    await userEvent.click(screen.getByRole('checkbox', { name: 'filters.disabled' }));
    expect(order()).toEqual(['custom-old']);
  });

  it('searches names, descriptions and ids', async () => {
    renderPage();
    await screen.findByText('vuln-exposure-名称');
    await userEvent.type(screen.getByRole('textbox', { name: 'searchPlaceholder' }), '  device ');
    expect(order()).toEqual(['device-inspection']);
  });

  it('pages twelve scenes at a time', async () => {
    hubAPI.sceneSuites.mockResolvedValue({ data: Array.from({ length: 13 }, (_, index) => suite(`s-${String(index).padStart(2, '0')}`, { packageOrder: index })) });
    renderPage();
    await screen.findByText('s-00-名称');
    expect(order()).toHaveLength(12);
    await userEvent.click(screen.getByRole('button', { name: 'pagination.next' }));
    expect(order()).toEqual(['s-12']);
  });

  it('installs with progress in the bottom-right window', async () => {
    hubAPI.installStream.mockImplementation(async (_type: string, _id: string, onProgress: (event: unknown) => void) => {
      onProgress({ event: 'start', id: 'hq-alerts', type: 'component', name: 'hq', total: 1, items: [{ type: 'webui', id: 'hq_ui', status: 'pending' }] });
      onProgress({ event: 'item', id: 'hq-alerts', type: 'component', name: 'hq', total: 1, item: { type: 'webui', id: 'hq_ui', status: 'installed' } });
      onProgress({ event: 'complete', id: 'hq-alerts', type: 'component', name: 'hq', total: 1 });
    });
    renderPage();
    await userEvent.click(within(card(await screen.findByText('hq-alerts-名称').then(() => 'hq-alerts'))).getByRole('button', { name: 'actions.install' }));
    expect(hubAPI.installStream).toHaveBeenCalledWith('component', 'hq-alerts', expect.any(Function));
    const dock = await screen.findByRole('complementary');
    expect(within(dock).getByText('progress.installSuccess')).toBeInTheDocument();
    expect(within(dock).getByText('progress.itemStatus.installed')).toBeInTheDocument();
    expect(toast.success).toHaveBeenCalledWith('toast.installed');
  });

  it.each(['cards', 'list'])('uninstalls only after the confirmation in %s view', async (view) => {
    window.localStorage.setItem('flocks:plugin-view:scene-suites', view);
    renderPage();
    await screen.findByText('device-inspection-名称');
    confirm.mockResolvedValueOnce(false);
    await userEvent.click(within(card('device-inspection')).getByRole('button', { name: 'actions.uninstall' }));
    expect(hubAPI.uninstall).not.toHaveBeenCalled();
    await userEvent.click(within(card('device-inspection')).getByRole('button', { name: 'actions.uninstall' }));
    await waitFor(() => expect(hubAPI.uninstall).toHaveBeenCalledWith('component', 'device-inspection'));
    expect(confirm).toHaveBeenLastCalledWith(expect.objectContaining({ title: 'confirm.uninstallTitle', variant: 'danger' }));
  });

  describe('a custom scene its extension can delete', () => {
    const DELETABLE = { ...CUSTOM_OLD, deletable: true };
    const DELETABLE_AVAILABLE = { ...CUSTOM_AVAILABLE, deletable: true };

    beforeEach(() => {
      hubAPI.sceneSuites.mockResolvedValue({ data: [DELETABLE, DELETABLE_AVAILABLE, INSTALLED, CUSTOM_NEW] });
    });

    async function openUninstall(view = 'cards'): Promise<HTMLElement> {
      window.localStorage.setItem('flocks:plugin-view:scene-suites', view);
      renderPage();
      await screen.findByText('custom-old-名称');
      await userEvent.click(within(card('custom-old')).getByRole('button', { name: 'actions.uninstall' }));
      return screen.findByTestId('scene-uninstall-dialog');
    }

    it('offers 仅卸载 (preselected) and 卸载并删除 in place of the plain confirmation', async () => {
      const dialog = await openUninstall();
      expect(confirm).not.toHaveBeenCalled();
      expect(within(dialog).getByRole('radio', { name: /confirm\.uninstallOnly/ })).toBeChecked();
      expect(within(dialog).getByRole('radio', { name: /confirm\.uninstallAndDelete/ })).not.toBeChecked();
      await userEvent.click(within(dialog).getByRole('button', { name: 'confirm.uninstallConfirm' }));
      await waitFor(() => expect(hubAPI.uninstall).toHaveBeenCalledWith('component', 'custom-old'));
      expect(sceneSuitesAPI.remove).not.toHaveBeenCalled();
      expect(screen.queryByTestId('scene-uninstall-dialog')).toBeNull();
      expect(toast.success).toHaveBeenCalledWith('toast.uninstalled');
    });

    it.each(['cards', 'list'])('卸载并删除 uninstalls first, then deletes in %s view', async (view) => {
      const dialog = await openUninstall(view);
      expect(screen.getByTestId('location')).toHaveTextContent(/^\/scenes\/suites$/);
      await userEvent.click(within(dialog).getByRole('radio', { name: /confirm\.uninstallAndDelete/ }));
      await userEvent.click(within(dialog).getByRole('button', { name: 'confirm.uninstallAndDeleteConfirm' }));
      await waitFor(() => expect(sceneSuitesAPI.remove).toHaveBeenCalledWith('custom-old'));
      expect(hubAPI.uninstall).toHaveBeenCalledWith('component', 'custom-old');
      expect(hubAPI.uninstall.mock.invocationCallOrder[0]).toBeLessThan(sceneSuitesAPI.remove.mock.invocationCallOrder[0]);
      const dock = await screen.findByRole('complementary');
      expect(within(dock).getByText('progress.uninstallDeleteSuccess')).toBeInTheDocument();
      expect(within(dock).getByText('progress.steps.deletePackage')).toBeInTheDocument();
      expect(toast.success).toHaveBeenCalledWith('toast.uninstalledDeleted');
    });

    it('does nothing when the dialog is cancelled', async () => {
      const dialog = await openUninstall();
      await userEvent.click(within(dialog).getByRole('radio', { name: /confirm\.uninstallAndDelete/ }));
      await userEvent.click(within(dialog).getByRole('button', { name: 'button.cancel' }));
      expect(screen.queryByTestId('scene-uninstall-dialog')).toBeNull();
      expect(hubAPI.uninstall).not.toHaveBeenCalled();
      expect(sceneSuitesAPI.remove).not.toHaveBeenCalled();
    });

    it('does not delete when the uninstall fails', async () => {
      hubAPI.uninstall.mockRejectedValueOnce(new Error('boom'));
      const dialog = await openUninstall();
      await userEvent.click(within(dialog).getByRole('radio', { name: /confirm\.uninstallAndDelete/ }));
      await userEvent.click(within(dialog).getByRole('button', { name: 'confirm.uninstallAndDeleteConfirm' }));
      await waitFor(() => expect(toast.error).toHaveBeenCalledWith('toast.uninstallFailed', expect.anything()));
      expect(sceneSuitesAPI.remove).not.toHaveBeenCalled();
    });

    it('a delete that failed after the uninstall is retried as a delete', async () => {
      sceneSuitesAPI.remove.mockRejectedValueOnce(new Error('busy'));
      const dialog = await openUninstall();
      // Once uninstalled, the scene is listed as not installed.
      hubAPI.sceneSuites.mockResolvedValue({ data: [{ ...DELETABLE, installed: false, state: 'available', installedVersion: null, enabled: null }, DELETABLE_AVAILABLE] });
      await userEvent.click(within(dialog).getByRole('radio', { name: /confirm\.uninstallAndDelete/ }));
      await userEvent.click(within(dialog).getByRole('button', { name: 'confirm.uninstallAndDeleteConfirm' }));
      await waitFor(() => expect(toast.error).toHaveBeenCalledWith('toast.deleteFailedUninstalled', expect.anything()));
      const dock = await screen.findByRole('complementary');
      expect(within(dock).getByText('progress.deleteAfterUninstall')).toBeInTheDocument();
      await userEvent.click(within(dock).getByRole('button', { name: 'progress.retry' }));
      await waitFor(() => expect(sceneSuitesAPI.remove).toHaveBeenCalledTimes(2));
      expect(confirm).toHaveBeenCalledWith(expect.objectContaining({ title: 'confirm.deleteTitle', variant: 'danger' }));
      expect(hubAPI.uninstall).toHaveBeenCalledTimes(1);
      await waitFor(() => expect(toast.success).toHaveBeenCalledWith('toast.deleted'));
      // The failed card made way for the delete's own: no stale failure, no retry left on it.
      await waitFor(() => expect(within(dock).queryByText('progress.deleteAfterUninstall')).toBeNull());
      expect(within(dock).queryByRole('button', { name: 'progress.retry' })).toBeNull();
    });

    it('retries only the delete once the uninstall is done, whatever the catalog says by then', async () => {
      sceneSuitesAPI.remove.mockRejectedValueOnce(new Error('busy'));
      const dialog = await openUninstall();
      await userEvent.click(within(dialog).getByRole('radio', { name: /confirm\.uninstallAndDelete/ }));
      await userEvent.click(within(dialog).getByRole('button', { name: 'confirm.uninstallAndDeleteConfirm' }));
      await waitFor(() => expect(toast.error).toHaveBeenCalledWith('toast.deleteFailedUninstalled', expect.anything()));
      // The catalog still (or again) shows the scene installed: the retry is the failed step, not a new uninstall.
      const dock = await screen.findByRole('complementary');
      await userEvent.click(within(dock).getByRole('button', { name: 'progress.retry' }));
      await waitFor(() => expect(sceneSuitesAPI.remove).toHaveBeenCalledTimes(2));
      expect(screen.queryByTestId('scene-uninstall-dialog')).toBeNull();
      expect(hubAPI.uninstall).toHaveBeenCalledTimes(1);
    });

    it.each(['cards', 'list'])('deletes an uninstalled custom scene after a confirmation in %s view', async (view) => {
      window.localStorage.setItem('flocks:plugin-view:scene-suites', view);
      renderPage();
      await screen.findByText('custom-available-名称');
      // Not installed: 删除 where an installed scene has 卸载.
      expect(within(card('custom-available')).queryByRole('button', { name: 'actions.uninstall' })).toBeNull();
      confirm.mockResolvedValueOnce(false);
      await userEvent.click(within(card('custom-available')).getByRole('button', { name: 'actions.delete' }));
      expect(sceneSuitesAPI.remove).not.toHaveBeenCalled();
      await userEvent.click(within(card('custom-available')).getByRole('button', { name: 'actions.delete' }));
      await waitFor(() => expect(sceneSuitesAPI.remove).toHaveBeenCalledWith('custom-available'));
      expect(confirm).toHaveBeenLastCalledWith(expect.objectContaining({ title: 'confirm.deleteTitle', variant: 'danger' }));
      expect(hubAPI.uninstall).not.toHaveBeenCalled();
      expect(toast.success).toHaveBeenCalledWith('toast.deleted');
    });

    it('keeps the plain confirmation, and no 删除, for scenes nothing can delete', async () => {
      renderPage();
      await screen.findByText('custom-new-名称');
      // A custom scene its extension does not list deletable, and a built-in one.
      await userEvent.click(within(card('custom-new')).getByRole('button', { name: 'actions.uninstall' }));
      await waitFor(() => expect(hubAPI.uninstall).toHaveBeenCalledWith('component', 'custom-new'));
      expect(confirm).toHaveBeenCalledWith(expect.objectContaining({ title: 'confirm.uninstallTitle' }));
      expect(screen.queryByTestId('scene-uninstall-dialog')).toBeNull();
      expect(within(card('device-inspection')).queryByRole('button', { name: 'actions.delete' })).toBeNull();
    });
  });

  it('asks before switching a scene off, not before switching it on', async () => {
    renderPage();
    await screen.findByText('device-inspection-名称');
    await userEvent.click(within(card('device-inspection')).getByRole('switch'));
    await waitFor(() => expect(sceneSuitesAPI.setEnabled).toHaveBeenCalledWith('device-inspection', false));
    expect(confirm).toHaveBeenCalledWith(expect.objectContaining({ title: 'confirm.disableTitle' }));
    confirm.mockClear();
    await userEvent.click(within(card('custom-old')).getByRole('switch'));
    await waitFor(() => expect(sceneSuitesAPI.setEnabled).toHaveBeenCalledWith('custom-old', true));
    expect(confirm).not.toHaveBeenCalled();
  });

  it('opens the workbench from 配置 with the configuration guide', async () => {
    renderPage();
    await userEvent.click(within(card(await screen.findByText('vuln-exposure-名称').then(() => 'vuln-exposure'))).getByRole('button', { name: 'actions.configure' }));
    await waitFor(() => expect(screen.getByTestId('location').textContent).toContain('tab=workbench'));
    const chat = await screen.findByTestId('session-chat');
    expect(await within(chat).findByText('workbench.configure')).toBeInTheDocument();
  });

  it('offers the configuration guide once the scene\'s own fields are read', async () => {
    let answer: (value: unknown) => void = () => {};
    sceneSuitesAPI.config.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
    renderPage('/scenes/suites?scene=vuln-exposure&tab=workbench&detail=overview');
    const chat = await screen.findByTestId('session-chat');
    expect(within(chat).queryByText('workbench.configure')).toBeNull();
    answer({ data: {
      suiteId: 'vuln-exposure', declared: true, values: {}, version: 0, missing: ['region'], problems: {}, versions: [], state: 'unconfigured',
      fields: [{ key: 'region', label: '区域', type: 'string', required: true }],
    } });
    await userEvent.click(await within(chat).findByText('workbench.configure'));
    await waitFor(() => expect(screen.getByTestId('chat-prefill').textContent).toContain('区域'));
  });

  it('updates from the versions tab with the update stream', async () => {
    renderPage('/scenes/suites?scene=vuln-exposure&tab=detail&detail=versions');
    expect(await screen.findByText('结果依据优化')).toBeInTheDocument();
    await userEvent.click(await screen.findByRole('button', { name: 'actions.update' }));
    await waitFor(() => expect(hubAPI.updateStream).toHaveBeenCalledWith('component', 'vuln-exposure', expect.any(Function)));
  });

  it('tells an update refused because the scene is busy as a notice, not a failure', async () => {
    const busy = '该场景正在安装、更新或卸载，请等这次操作结束后再试。';
    hubAPI.updateStream.mockRejectedValueOnce(Object.assign(new Error(busy), { status: 409, detail: { code: 'scene_busy', message: busy } }));
    renderPage('/scenes/suites?scene=vuln-exposure&tab=detail&detail=versions');
    await userEvent.click(await screen.findByRole('button', { name: 'actions.update' }));
    await waitFor(() => expect(toast.warning).toHaveBeenCalledWith('toast.busy', busy));
    expect(toast.error).not.toHaveBeenCalledWith('toast.updateFailed', expect.anything());
    const dock = await screen.findByTestId('scene-operation-dock');
    expect(within(dock).getByText('progress.busy')).toBeInTheDocument();
    expect(within(dock).getByText(busy)).toHaveClass('bg-amber-50');
  });

  it('keeps 立即更新 off while the new version needs settings filled in', async () => {
    sceneSuitesAPI.updateCheck.mockResolvedValue({ data: {
      ok: false, targetVersion: '1.1.0', incompatible: {}, prepared: {},
      missing: [{ key: 'owner', label: '负责人', type: 'string', required: true, options: [], description: '' }],
    } });
    sceneSuitesAPI.savePrepared.mockResolvedValue({ data: { ok: true, targetVersion: '1.1.0', missing: [], incompatible: {}, prepared: {} } });
    renderPage('/scenes/suites?scene=vuln-exposure&tab=detail&detail=versions');
    const button = await screen.findByRole('button', { name: 'actions.update' });
    await waitFor(() => expect(button).toBeDisabled());
    await userEvent.type(await screen.findByRole('textbox', { name: '负责人 *' }), '安全组');
    await userEvent.click(screen.getByRole('button', { name: 'versions.prepareSave' }));
    expect(sceneSuitesAPI.savePrepared).toHaveBeenCalledWith('vuln-exposure', '1.1.0', { owner: '安全组' });
    await waitFor(() => expect(screen.getByRole('button', { name: 'actions.update' })).toBeEnabled());
  });

  it('renders the README and other files of the scene', async () => {
    renderPage('/scenes/suites?scene=device-inspection&tab=detail&detail=files');
    expect(await screen.findByRole('heading', { name: '场景说明' }, { timeout: 8000 })).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'files.viewRaw' }));
    expect(screen.getByText(/# 场景说明/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'manifest.json' }));
    expect(await screen.findByText('{"id": "x"}')).toBeInTheDocument();
  });

  it('creates a group and moves a scene into it', async () => {
    sceneSuitesAPI.createGroup.mockResolvedValue({ data: { groups: [{ id: 'g1', name: '日常运营' }], members: { 'hq-alerts': 'g1' } } });
    renderPage();
    await screen.findByText('hq-alerts-名称');
    await userEvent.click(screen.getByRole('button', { name: 'groups.create' }));
    const dialog = screen.getByRole('dialog', { name: 'groups.create' });
    await userEvent.type(within(dialog).getByRole('textbox'), '日常运营');
    await userEvent.selectOptions(within(dialog).getByRole('combobox'), 'hq-alerts');
    await userEvent.click(within(dialog).getByRole('button', { name: 'groups.save' }));
    expect(sceneSuitesAPI.createGroup).toHaveBeenCalledWith('日常运营', 'hq-alerts');
    await userEvent.click(await screen.findByRole('button', { name: '日常运营' }));
    expect(order()).toEqual(['hq-alerts']);
    // A group with scenes cannot be deleted.
    expect(screen.getByRole('button', { name: 'groups.delete：日常运营' })).toBeDisabled();
  });

  it('shows the saved groups under StrictMode (effects run, clean up and run again)', async () => {
    sceneSuitesAPI.groups.mockResolvedValue({ data: { groups: [{ id: 'g1', name: '日常运营' }], members: { 'hq-alerts': 'g1' } } });
    render(
      <StrictMode>
        <MemoryRouter initialEntries={['/scenes/suites']}>
          <SceneSuitesPage />
        </MemoryRouter>
      </StrictMode>,
    );
    expect(await screen.findByRole('button', { name: '日常运营' })).toBeInTheDocument();
  });

  it('offers list removal actions according to the scene state and maintenance permission', async () => {
    window.localStorage.setItem('flocks:plugin-view:scene-suites', 'list');
    const deletable = { ...CUSTOM_AVAILABLE, deletable: true };
    const readOnly = { ...INSTALLED, canMaintain: false };
    hubAPI.sceneSuites.mockResolvedValue({ data: [deletable, readOnly, CUSTOM_OLD, AVAILABLE, LOCKED, SOON] });
    renderPage();
    const table = await screen.findByRole('table');
    expect(within(table).getAllByRole('row')).toHaveLength(7);
    expect(within(card(CUSTOM_OLD.id)).getByRole('button', { name: 'actions.uninstall' })).toBeEnabled();
    expect(within(card(deletable.id)).getByRole('button', { name: 'actions.delete' })).toBeEnabled();
    expect(within(card(readOnly.id)).getByRole('button', { name: 'actions.uninstall' })).toBeDisabled();
    for (const suite of [AVAILABLE, LOCKED, SOON]) {
      expect(within(card(suite.id)).queryByRole('button', { name: /actions\.(uninstall|delete)/ })).toBeNull();
    }
  });

  it('reflows list rows on narrow screens while keeping the desktop table and its actions', async () => {
    window.localStorage.setItem('flocks:plugin-view:scene-suites', 'list');
    try {
      renderPage();
      const table = await screen.findByRole('table');
      const row = table.querySelector<HTMLElement>('tr[data-suite-id="device-inspection"]')!;
      const [, name, , enabled, actions] = within(row).getAllByRole('cell');
      expect(table).toHaveClass('block', 'lg:table');
      expect(row).toHaveClass('grid', 'lg:table-row');
      expect(name).toHaveClass('col-span-2', 'lg:max-w-0');
      expect(enabled).toHaveClass('col-start-1', 'row-start-3');
      expect(actions).toHaveClass('col-start-2', 'row-start-3', 'lg:sticky', 'lg:right-0');
      expect(within(actions).getByRole('button', { name: 'actions.editConfig' }).parentElement).toHaveClass('flex-wrap', 'lg:flex-nowrap');
      expect(within(enabled).getByRole('switch')).toBeInTheDocument();
    } finally {
      window.localStorage.removeItem('flocks:plugin-view:scene-suites');
    }
  });

  it('closes the drawer when its scene becomes locked', async () => {
    renderPage('/scenes/suites?scene=asset-management&tab=detail');
    await screen.findByText('asset-management-名称');
    await waitFor(() => expect(screen.getByTestId('location').textContent).toBe('/scenes/suites'));
    expect(toast.warning).toHaveBeenCalledWith('drawer.accessLost');
    expect(toast.warning).toHaveBeenCalledTimes(1);
  });

  it('leaves the address alone while kept in a hidden tab', async () => {
    renderPage('/scenes/suites?scene=asset-management&tab=detail', { active: false });
    await screen.findByText('asset-management-名称');
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(screen.getByTestId('location').textContent).toBe('/scenes/suites?scene=asset-management&tab=detail');
    expect(toast.warning).not.toHaveBeenCalled();
  });

  it('does not close a hidden tab\'s drawer on Escape', async () => {
    renderPage('/scenes/suites?scene=device-inspection&tab=detail&detail=overview', { active: false });
    await screen.findAllByText('device-inspection-名称');
    await userEvent.keyboard('{Escape}');
    expect(screen.getByTestId('location').textContent).toContain('scene=device-inspection');
  });

  it('starts a new workbench conversation for each scene', async () => {
    chatMounts.length = 0;
    renderPage('/scenes/suites?scene=vuln-exposure&tab=workbench&detail=overview');
    await waitFor(() => expect(chatMounts.length).toBe(1));
    await userEvent.click(screen.getByTestId('go-other-workbench'));
    await waitFor(() => expect(screen.getByTestId('location').textContent).toContain('scene=device-inspection'));
    await waitFor(() => expect(chatMounts.length).toBe(2));
  });

  describe('pinning to the top navigation', () => {
    const ready = { installed: true, state: 'installed' as const, installedVersion: '1.0.0', enabled: true, configured: true, configState: 'validated' as const };
    const BOARD = suite('board', { ...ready, workspaceId: 'board_ui', packageOrder: 0 });
    const PINNED = suite('pinned', { ...ready, workspaceId: 'pinned_ui', pinOrder: 0, packageOrder: 1 });
    const PLAIN = suite('plain', { ...ready, hasWebui: false, workspaceId: null, composition: ['Skill'], packageOrder: 3 });

    it('is done from the + of the top navigation only: cards and table rows carry no pin', async () => {
      hubAPI.sceneSuites.mockResolvedValue({ data: [BOARD, PINNED, PLAIN] });
      const view = renderPage();
      await screen.findByText('board-名称');
      for (const id of ['board', 'pinned', 'plain']) {
        expect(within(card(id)).queryByRole('button', { name: /pin/i })).toBeNull();
      }
      // The other card actions are where they were.
      expect(within(card('board')).getByRole('button', { name: 'actions.uninstall' })).toBeInTheDocument();
      view.unmount();
      __resetSceneSuiteUpdatesForTesting();
      window.localStorage.setItem('flocks:plugin-view:scene-suites', 'list');
      try {
        renderPage();
        const table = await screen.findByRole('table');
        expect(within(table).queryByRole('button', { name: /pin/i })).toBeNull();
      } finally {
        window.localStorage.removeItem('flocks:plugin-view:scene-suites');
      }
      expect(sceneSuitesAPI.pin).not.toHaveBeenCalled();
      expect(sceneSuitesAPI.unpin).not.toHaveBeenCalled();
    });

    it('works a card button from the keyboard without opening the card', async () => {
      hubAPI.sceneSuites.mockResolvedValue({ data: [BOARD] });
      renderPage();
      await screen.findByText('board-名称');
      for (const key of ['{Enter}', ' ']) {
        within(card('board')).getByRole('button', { name: 'actions.group' }).focus();
        await userEvent.keyboard(key);
        // The button did its own work (the move dialog), and the card under it did not open.
        await userEvent.click(await screen.findByRole('button', { name: 'groups.cancel' }));
        expect(screen.getByTestId('location').textContent).toBe('/scenes/suites');
      }
    });

    it('tells where scenes are pinned from, once there is one to pin', async () => {
      hubAPI.sceneSuites.mockResolvedValue({ data: [BOARD, PLAIN] });
      const view = renderPage();
      expect(await screen.findByText('pinHint')).toBeInTheDocument();
      view.unmount();
      __resetSceneSuiteUpdatesForTesting();
      // No scene has pages of its own: the + has nothing to offer.
      hubAPI.sceneSuites.mockResolvedValue({ data: [PLAIN] });
      renderPage();
      await screen.findByText('plain-名称');
      expect(screen.queryByText('pinHint')).not.toBeInTheDocument();
    });
  });

  describe('opening a scene in a browser tab of its own', () => {
    const ready = { installed: true, state: 'installed' as const, installedVersion: '1.0.0', enabled: true, configured: true, configState: 'validated' as const };
    const workspace = (id: string, over: Record<string, unknown> = {}) => ({
      id, title: id, route: `/contracts/webui/workspaces/${id}`, placement: 'sceneWorkspace', enabled: true, locked: false, pages: [], ...over,
    });
    const OPENS = suite('opens', { ...ready, workspaceId: 'opens_ui', packageOrder: 0 });
    // Nothing that opens in a tab now: switched off, still to configure, no pages of its own, its
    // workspace closed or not listed, the scene locked by its licence.
    const OFF = suite('off', { ...ready, enabled: false, workspaceId: 'off_ui', packageOrder: 1 });
    const UNCONFIGURED = suite('unconfigured', { ...ready, configured: false, configState: 'unconfigured', workspaceId: 'unconfigured_ui', packageOrder: 2 });
    const NO_WEBUI = suite('no-webui', { ...ready, hasWebui: false, workspaceId: null, composition: ['Skill'], packageOrder: 3 });
    const CLOSED = suite('closed', { ...ready, workspaceId: 'closed_ui', packageOrder: 4 });
    const UNLISTED = suite('unlisted', { ...ready, workspaceId: 'unlisted_ui', packageOrder: 5 });
    const LICENSED = suite('licensed', { ...ready, locked: true, lockReason: 'license', workspaceId: 'licensed_ui', packageOrder: 6 });

    beforeEach(() => {
      hubAPI.sceneSuites.mockResolvedValue({ data: [OPENS, OFF, UNCONFIGURED, NO_WEBUI, CLOSED, UNLISTED, LICENSED] });
      contractNav.workspaces = [
        workspace('opens_ui'),
        workspace('off_ui', { enabled: false }),
        workspace('unconfigured_ui', { locked: true, lockReason: 'unconfigured' }),
        workspace('closed_ui', { locked: true }),
        workspace('licensed_ui', { locked: true, lockReason: 'license' }),
      ];
    });

    const opensInTab = () => Array.from(document.querySelectorAll('a[data-scene-standalone]'));

    // jsdom opens no tab: what counts is that the page leaves the click to the browser (not cancelled).
    const clickLeftToBrowser = (link: HTMLElement) => fireEvent.click(link);

    it('is offered on the card of a scene that opens, and on no other', async () => {
      renderPage();
      await screen.findByText('opens-名称');
      const link = within(card('opens')).getByRole('link', { name: 'actions.openStandalone' });
      expect(opensInTab()).toEqual([link]);
      expect(link).toHaveAttribute('href', '/contracts/webui/workspaces/opens_ui?standalone=1');
      expect(link).toHaveAttribute('target', '_blank');
      expect(link.getAttribute('rel')).toContain('noopener');
      expect(link).toHaveAttribute('title', 'actions.openStandalone');
      // Dragging it drags the card (to a group), as from the card's other icons.
      expect(link).toHaveAttribute('draggable', 'false');
      // Last in the card's footer, after its other actions.
      expect(link.parentElement?.lastElementChild).toBe(link);
      // A filled button that says what it does, inverted in the dark theme (a dark fill would be the card's own there).
      expect(link).toHaveTextContent('actions.openInNewTab');
      expect(link).toHaveClass('bg-zinc-950', 'text-white', 'dark:bg-zinc-100', 'dark:text-zinc-950');
    });

    it('opens the tab without opening the card under it', async () => {
      renderPage();
      await screen.findByText('opens-名称');
      expect(clickLeftToBrowser(within(card('opens')).getByRole('link', { name: 'actions.openStandalone' }))).toBe(true);
      expect(screen.getByTestId('location').textContent).toBe('/scenes/suites');
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });

    it('reads the workspaces again on 刷新, with the scenes', async () => {
      renderPage();
      await screen.findByText('opens-名称');
      await userEvent.click(screen.getByRole('button', { name: 'refresh' }));
      expect(contractNav.refetch).toHaveBeenCalled();
    });

    it('is offered in the list too, without opening the row', async () => {
      window.localStorage.setItem('flocks:plugin-view:scene-suites', 'list');
      try {
        renderPage();
        const table = await screen.findByRole('table');
        const link = within(table).getByRole('link', { name: 'actions.openStandalone' });
        expect(opensInTab()).toEqual([link]);
        expect(link.closest('tr')).toHaveAttribute('data-suite-id', 'opens');
        expect(link).toHaveTextContent('actions.openInNewTab');
        expect(link).toHaveAttribute('href', '/contracts/webui/workspaces/opens_ui?standalone=1');
        expect(clickLeftToBrowser(link)).toBe(true);
        expect(screen.getByTestId('location').textContent).toBe('/scenes/suites');
      } finally {
        window.localStorage.removeItem('flocks:plugin-view:scene-suites');
      }
    });
  });

  it("gives the layout's account menu a place at the foot of the groups column, inside the layout only", async () => {
    const giveSlot = vi.fn();
    const view = render(
      <MemoryRouter initialEntries={['/scenes/suites']}>
        <LayoutAccountSlotContext.Provider value={giveSlot}>
          <SceneSuitesPage />
        </LayoutAccountSlotContext.Provider>
      </MemoryRouter>,
    );
    await screen.findByText('vuln-exposure-名称');
    const slot = document.querySelector('[data-layout-account-slot]') as HTMLElement;
    expect(giveSlot.mock.lastCall?.[0]).toBe(slot);
    // Last in the column the groups head, kept at its foot.
    const column = slot.parentElement!;
    expect(column).toContainElement(screen.getByRole('navigation', { name: 'groups.title' }));
    expect(column.lastElementChild).toBe(slot);
    expect(slot).toHaveClass('mt-auto', 'sticky', 'bottom-0');
    view.unmount();
    expect(giveSlot.mock.lastCall?.[0]).toBeNull();
    // Outside the layout: no place for a menu that is not there.
    __resetSceneSuiteUpdatesForTesting();
    renderPage();
    await screen.findByText('vuln-exposure-名称');
    expect(document.querySelector('[data-layout-account-slot]')).toBeNull();
  });

  it('opens a scene whose workspace is waiting for its configuration and says why', async () => {
    hubAPI.sceneSuites.mockResolvedValue({ data: ALL.map((item) => (item.id === 'vuln-exposure' ? { ...item, workspaceId: 'vuln-exposure-ui' } : item)) });
    renderPage('/scenes/suites?workspace=vuln-exposure-ui&reason=unconfigured');
    await screen.findByText('vuln-exposure-名称');
    await waitFor(() => expect(screen.getByTestId('location').textContent).toContain('scene=vuln-exposure&tab=workbench'));
    expect(toast.info).toHaveBeenCalledWith('notice.workspaceUnconfigured');
    // Said once, however often the page renders before the new address is in.
    expect(toast.info).toHaveBeenCalledTimes(1);
  });
});
