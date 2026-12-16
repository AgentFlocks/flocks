import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation, type RouteObject } from 'react-router-dom';
import Layout from './Layout';
import { LayoutAccountSlotContext } from './LayoutAccountSlot';
import registry from '@ext/registry';
import { ThemeProvider } from '@/contexts/ThemeContext';

const {
  checkUpdate, getCurrentRelease, noteOlderBackend, enterpriseSituation, enterpriseVersionInfo, onboardingAPI, sessionApi,
  getActiveNotifications, ackNotification, getNotificationAckStatus,
  productNameContextValue,
  useAuth, useWebUIContractPages, useSceneSuiteUpdates, useTaskDashboard,
  confirmMock, changeLanguage, updateModalProps, updateModalMounts, notificationModal,
} = vi.hoisted(() => ({
  changeLanguage: vi.fn(),
  checkUpdate: vi.fn(),
  getCurrentRelease: vi.fn(),
  noteOlderBackend: vi.fn(),
  enterpriseSituation: vi.fn(),
  enterpriseVersionInfo: vi.fn(),
  onboardingAPI: { getStatus: vi.fn() },
  sessionApi: { create: vi.fn() },
  getActiveNotifications: vi.fn(),
  ackNotification: vi.fn(),
  getNotificationAckStatus: vi.fn(),
  productNameContextValue: {
    productName: 'Flocks', configuredDisplayName: null as string | null, logoUrl: '/favicon.svg' as string | null,
    setPageTitle: vi.fn(),
  },
  useAuth: vi.fn(),
  useWebUIContractPages: vi.fn(),
  useSceneSuiteUpdates: vi.fn(() => ({ hasUnseenSuites: false })),
  useTaskDashboard: vi.fn(() => ({ counts: { running: 1, queued: 2 } })),
  confirmMock: vi.fn(() => Promise.resolve(true)),
  updateModalProps: [] as Record<string, unknown>[],
  // What each dialog started out with (a new one, not new props).
  updateModalMounts: [] as Record<string, unknown>[],
  notificationModal: vi.fn(),
}));

vi.mock('@/api/update', () => ({ checkUpdate, getCurrentRelease, noteOlderBackend, DEFAULT_UPDATE_CHANNEL: 'default' }));
vi.mock('@/api/enterpriseUpgrade', () => ({
  enterpriseUpgradeApi: { situation: enterpriseSituation },
  enterpriseVersionInfo,
}));
vi.mock('@/api/onboarding', () => ({ onboardingAPI }));
vi.mock('@/api/session', () => ({ sessionApi }));
vi.mock('@/api/notifications', () => ({ getActiveNotifications, ackNotification, getNotificationAckStatus }));
vi.mock('@/components/common/InstallationResultBanner', () => ({ InstallationResultBanner: () => null }));
vi.mock('@/contexts/AuthContext', () => ({ useAuth }));
vi.mock('@/contexts/ProductNameContext', () => ({ useProductName: () => productNameContextValue }));
vi.mock('@/components/common/ConfirmDialog', () => ({ useConfirm: () => confirmMock }));
// The app wraps the layout in its toast provider; the scene pin menu in the header uses it.
vi.mock('@/components/common/Toast', () => ({ useToast: () => ({ success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() }) }));
vi.mock('@/hooks/useSceneSuiteUpdates', () => ({ useSceneSuiteUpdates }));
vi.mock('@/hooks/useWebUIContractPages', () => ({ useWebUIContractPages }));
vi.mock('@/hooks/useTasks', () => ({ useTaskDashboard }));
// Open-tab records stay in memory unless a test opts into the real, stored ones.
const openTabsHook = vi.hoisted(() => ({ real: false }));
vi.mock('@/hooks/useLayoutOpenTabs', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/hooks/useLayoutOpenTabs')>();
  return {
    useLayoutOpenTabs: (...args: Parameters<typeof actual.useLayoutOpenTabs>) => {
      const stored = actual.useLayoutOpenTabs(...args);
      const inMemory = React.useState<any[]>([]);
      return openTabsHook.real ? stored : inMemory;
    },
  };
});
vi.mock('@/hooks/useWorkspacePageOrders', () => ({ useWorkspacePageOrders: () => ({ apply: (_id: string, items: any[]) => items, applyNav: (_id: string, items: any[]) => items }) }));
// The history panel is heavy (sessions, SSE); it has its own test.
vi.mock('./SessionHistoryPanel', () => ({ default: () => <div data-testid="history-panel" /> }));
vi.mock('@/components/common/UpdateModal', () => {
  function UpdateModalMock(props: Record<string, unknown>) {
    updateModalProps.push(props);
    React.useEffect(() => { updateModalMounts.push({ initialInfo: props.initialInfo, enterprise: props.enterprise }); }, []);
    React.useEffect(() => { (props.onPresented as (() => void) | undefined)?.(); }, [props.onPresented]);
    return <div role="dialog" aria-label="update-modal" />;
  }
  return { default: UpdateModalMock };
});
vi.mock('@/components/common/OnboardingModal', () => ({
  default: ({ onClose }: { onClose: () => void }) => (
    <div role="dialog" aria-label="onboarding"><button onClick={onClose}>close-onboarding</button></div>
  ),
}));
vi.mock('@/components/common/NotificationModal', () => ({
  default: (props: Record<string, unknown>) => {
    notificationModal(props);
    return null;
  },
}));
vi.mock('@/components/common/BackendStatusBanner', () => ({
  BackendStatusBanner: ({ inline }: { inline?: boolean }) => <div data-testid="backend-status-banner" data-inline={String(Boolean(inline))} />,
}));
// The default registry's own entry (the Flocks Pro page) is covered by
// extensions/registry.test.ts and pages/FlocksproUpgrade; here it stays out of the way.
vi.mock('@ext/registry', () => ({ default: { routes: [], navItems: [], settingsSections: [], slots: [], i18n: {} } }));

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, options?: Record<string, string>) => {
      if (options?.version) return `${key} ${options.version}`;
      if (options?.name) return `${key}:${options.name}`;
      if (options?.count !== undefined) return `${key}:${options.count}`;
      return key;
    },
    i18n: { language: 'zh-CN', changeLanguage },
  }),
}));

function RouteProbe() {
  const location = useLocation();
  return <div data-testid="probe">{`${location.pathname}${location.search}`}</div>;
}

const routes: RouteObject[] = [
  { index: true, element: <RouteProbe /> },
  { path: 'settings/system-logs', element: <div>system logs page</div> },
  { path: 'settings/account', element: <div>account page</div> },
  { path: '*', element: <RouteProbe /> },
];

function activeProbe(): HTMLElement {
  const probes = screen.getAllByTestId('probe').filter((el) => el.closest('[data-keep-alive-pane="active"]'));
  return probes[0] ?? screen.getAllByTestId('probe')[0];
}

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes><Route path="/*" element={<Layout contentRoutes={routes} />} /></Routes>
    </MemoryRouter>,
  );
}

function sceneWorkspace(id: string, title: string, over: Record<string, any> = {}) {
  return {
    id, title, titleEn: title, route: `/contracts/webui/workspaces/${id}`,
    icon: 'ShieldCheck', order: 20, enabled: true, placement: 'sceneWorkspace',
    defaultPageId: `${id}-overview`, sections: [],
    pages: [{ id: `${id}-overview`, title: `${title} 概览`, route: `/contracts/webui/${id}-overview`, icon: 'LayoutDashboard', order: 10, enabled: true, placement: 'home.after', buildHash: 'r', buildStatus: 'ready', workspaceId: id }],
    ...over,
  };
}

// The suite of each scene workspace, pinned in the order listed: the scenes that
// had a tab before the scene manager keep it until the user chooses.
function pinnedSuites(workspaces: any[]) {
  return workspaces.filter((workspace) => workspace.placement === 'sceneWorkspace').map((workspace, index) => ({
    id: `${workspace.id}-suite`, name: workspace.title, nameCn: workspace.title, version: '1.0.0', state: 'installed',
    installed: true, enabled: true, navPlacement: 'top', configured: true, configState: 'validated', canMaintain: true,
    category: '安全运营', hasWebui: true, workspaceId: workspace.id, origin: 'builtin', composition: ['WebUI'],
    locked: false, pinOrder: index,
  }));
}

beforeEach(() => {
  vi.clearAllMocks();
  updateModalProps.length = 0;
  updateModalMounts.length = 0;
  localStorage.clear();
  sessionStorage.clear();
  openTabsHook.real = false;
  Object.assign(productNameContextValue, { productName: 'Flocks', configuredDisplayName: null, logoUrl: '/favicon.svg' });
  useAuth.mockReturnValue({ user: { id: 'u1', username: 'admin', role: 'admin' }, logout: vi.fn() });
  onboardingAPI.getStatus.mockResolvedValue({ data: { completed: true } });
  checkUpdate.mockResolvedValue({ has_update: false, current_version: '2026.9.1' });
  getCurrentRelease.mockResolvedValue(null);
  enterpriseSituation.mockResolvedValue({ available: true, previous: null, install_root: '/opt/flockspro', can_start: true });
  getActiveNotifications.mockResolvedValue([]);
  getNotificationAckStatus.mockResolvedValue({ acknowledged: true });
  // Unless a test lists the suites, every scene workspace of the navigation is a pinned suite's.
  useSceneSuiteUpdates.mockImplementation(() => ({
    hasUnseenSuites: false,
    suites: pinnedSuites((useWebUIContractPages() as { workspaces?: any[] }).workspaces ?? []),
  }));
  useTaskDashboard.mockReturnValue({ counts: { running: 1, queued: 2 } });
  confirmMock.mockResolvedValue(true);
  useWebUIContractPages.mockReturnValue({ pages: [], workspaces: [], loading: false, error: null, refetch: vi.fn() });
});

describe('Layout chrome', () => {
  it('shows the product name and the workbench and workshop modules by default', async () => {
    renderAt('/');
    expect(screen.getByText('Flocks')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'workbench' })).toBeInTheDocument();
    expect(screen.getByTestId('history-panel')).toBeInTheDocument();
    const header = document.querySelector('[data-workspace-header]') as HTMLElement;
    const controls = ['language', 'theme', 'notifications', 'help'];
    expect(Array.from(header.querySelectorAll('button[aria-label], a[aria-label]'))
      .map((element) => element.getAttribute('aria-label'))
      .filter((label) => controls.includes(label!))).toEqual(controls);
    expect(header.querySelector('a[href^="/settings"]')).not.toBeInTheDocument();
    expect(within(header).getByRole('button', { name: 'sceneManagement' })).not.toHaveAttribute('aria-current');
  });

  it('offers the history resize handle only in the expanded workbench', async () => {
    renderAt('/');
    expect(screen.getByRole('separator', { name: 'history.resizeHeight' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'collapseNav' }));
    expect(screen.queryByRole('separator', { name: 'history.resizeHeight' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'expandNav' }));
    expect(screen.getByRole('separator', { name: 'history.resizeHeight' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'agentWorkshop' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/agents'));
    expect(screen.queryByRole('separator', { name: 'history.resizeHeight' })).not.toBeInTheDocument();
  });

  it('shares the resized width with the content area and preserves it when collapsed', () => {
    renderAt('/');
    const sidebar = document.querySelector('aside')!;
    const layout = sidebar.parentElement!;
    const resize = screen.getByRole('separator', { name: 'resizeNav' });
    expect(layout.style.getPropertyValue('--sidebar-width')).toBe('192px');
    fireEvent.keyDown(resize, { key: 'ArrowRight' });
    expect(layout.style.getPropertyValue('--sidebar-width')).toBe('208px');
    expect(sidebar).toHaveClass('w-[var(--sidebar-width)]');
    expect(screen.getByRole('main').parentElement).toHaveClass('lg:pl-[var(--sidebar-width)]');
    fireEvent.click(screen.getByRole('button', { name: 'collapseNav' }));
    expect(layout.style.getPropertyValue('--sidebar-width')).toBe('64px');
    expect(screen.queryByRole('separator', { name: 'resizeNav' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'expandNav' }));
    expect(layout.style.getPropertyValue('--sidebar-width')).toBe('208px');
  });

  it('puts the backend status banner in the content column, right above the page', () => {
    renderAt('/');
    const banner = screen.getByTestId('backend-status-banner');
    const main = document.querySelector('main') as HTMLElement;
    expect(banner).toHaveAttribute('data-inline', 'true');
    expect(banner.parentElement).toBe(main.parentElement);
    expect(banner.nextElementSibling).toBe(main);
  });

  it('shows the Flocks logo beside the product name', () => {
    renderAt('/');
    const header = document.querySelector('[data-workspace-header]') as HTMLElement;
    expect(header.querySelector('img[data-brand-logo]')).toHaveAttribute('src', '/favicon.svg');
  });

  it('keeps the Flocks logo beside a custom product name', () => {
    Object.assign(productNameContextValue, { productName: 'Acme SOC', configuredDisplayName: 'Acme SOC', logoUrl: '/favicon.svg' });
    renderAt('/');
    const header = document.querySelector('[data-workspace-header]') as HTMLElement;
    expect(header.querySelector('img[data-brand-logo]')).toHaveAttribute('src', '/favicon.svg');
    expect(within(header).getByText('Acme SOC')).toBeInTheDocument();
  });

  it('falls back to the initial mark when there is no logo', () => {
    Object.assign(productNameContextValue, { productName: 'Acme SOC', configuredDisplayName: 'Acme SOC', logoUrl: null });
    renderAt('/');
    const header = document.querySelector('[data-workspace-header]') as HTMLElement;
    expect(header.querySelector('img[data-brand-logo]')).toBeNull();
    expect(within(within(header).getByRole('link', { name: 'Acme SOC' })).getByText('A')).toBeInTheDocument();
    expect(within(header).getByText('Acme SOC')).toBeInTheDocument();
  });

  it('switches the sidebar to scene management from the module bar, and back to the remembered SOC page', async () => {
    const workspaces = [sceneWorkspace('soc_ui', 'SOC 工作区'), sceneWorkspace('code_audit_ui', '代码漏洞审计工作区')];
    useWebUIContractPages.mockReturnValue({ pages: [], workspaces, loading: false, error: null, refetch: vi.fn() });
    useSceneSuiteUpdates.mockReturnValue({ hasUnseenSuites: true, suites: pinnedSuites(workspaces) });
    renderAt('/');
    const menu = screen.getByRole('navigation', { name: 'modules' });
    // Workbench, workshop, the pinned scenes, scene management.
    expect(Array.from(menu.querySelectorAll('[data-header-module]')).map((item) => item.getAttribute('data-header-module')))
      .toEqual(['agent', 'agent-workshop', 'scene:soc_ui', 'scene:code_audit_ui', 'scene-management']);
    fireEvent.click(within(menu).getByRole('button', { name: 'SOC 工作区' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/contracts/webui/workspaces/soc_ui'));
    const sidebar = screen.getByRole('navigation', { name: 'moduleNavigation' });
    expect(within(sidebar).getByRole('link', { name: 'SOC 工作区 概览' })).toBeInTheDocument();
    const sceneMgmt = within(menu).getByRole('button', { name: /^sceneManagement/ });
    expect(within(sceneMgmt).getByText('newBadge')).toBeInTheDocument();
    fireEvent.click(sceneMgmt);
    await waitFor(() => expect(activeProbe().textContent).toBe('/scenes/suites'));
    expect(sceneMgmt).toHaveAttribute('aria-current', 'page');
    expect(within(menu).getByRole('button', { name: 'SOC 工作区' })).not.toHaveAttribute('aria-current');
    // The scene manager's page shows every scene on a card: its sidebar lists none of them, nor
    // anything of the module it came from.
    expect(sidebar.querySelectorAll('a, button')).toHaveLength(0);
    expect(screen.queryByTestId('history-panel')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'workbench' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/'));
    fireEvent.click(screen.getByRole('button', { name: 'SOC 工作区' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/contracts/webui/workspaces/soc_ui'));
    expect(sceneMgmt).not.toHaveAttribute('aria-current');
    fireEvent.click(sceneMgmt);
    await waitFor(() => expect(activeProbe().textContent).toBe('/scenes/suites'));
  });

  it("folds the sidebar on the scene manager's page, and leaves the fold the user chose to every other page", async () => {
    useWebUIContractPages.mockReturnValue({ pages: [], workspaces: [sceneWorkspace('soc_ui', 'SOC 工作区')], loading: false, error: null, refetch: vi.fn() });
    renderAt('/');
    const layout = document.querySelector('aside')!.parentElement!;
    expect(layout.style.getPropertyValue('--sidebar-width')).toBe('192px');
    fireEvent.click(screen.getByRole('button', { name: 'sceneManagement' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/scenes/suites'));
    // Folded, with nothing in it to unfold: the account menu at its foot stays.
    expect(layout.style.getPropertyValue('--sidebar-width')).toBe('64px');
    expect(screen.getByRole('navigation', { name: 'moduleNavigation' }).querySelectorAll('a, button')).toHaveLength(0);
    expect(screen.queryByRole('button', { name: /^(collapseNav|expandNav)$/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('separator', { name: 'resizeNav' })).not.toBeInTheDocument();
    expect(within(document.querySelector('aside')!).getByRole('button', { name: /admin/ })).toBeInTheDocument();
    // Not the user's fold: any other page has the sidebar as it was left, open...
    expect(localStorage.getItem('flocks_layout_sidebar_collapsed')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'SOC 工作区' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/contracts/webui/workspaces/soc_ui'));
    expect(layout.style.getPropertyValue('--sidebar-width')).toBe('192px');
    expect(screen.getByRole('separator', { name: 'resizeNav' })).toBeInTheDocument();
    // ...or folded, after the scene manager too.
    fireEvent.click(screen.getByRole('button', { name: 'collapseNav' }));
    fireEvent.click(screen.getByRole('button', { name: 'sceneManagement' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/scenes/suites'));
    fireEvent.click(screen.getByRole('button', { name: 'workbench' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/'));
    expect(layout.style.getPropertyValue('--sidebar-width')).toBe('64px');
    expect(screen.getByRole('button', { name: 'expandNav' })).toBeInTheDocument();
    expect(localStorage.getItem('flocks_layout_sidebar_collapsed')).toBe('true');
  });

  describe("the scene manager's page, which gives the account menu a place of its own", () => {
    // The page's part: a place for the account menu, as the scene manager's groups column has.
    function SlotPage() {
      const giveSlot = React.useContext(LayoutAccountSlotContext);
      return (
        <>
          <RouteProbe />
          {giveSlot && <div data-testid="account-slot" ref={giveSlot} />}
        </>
      );
    }
    const slotRoutes: RouteObject[] = [{ path: 'scenes/suites', element: <SlotPage /> }, ...routes];
    const renderWithSlot = (path: string) => render(
      <MemoryRouter initialEntries={[path]}>
        <Routes><Route path="/*" element={<Layout contentRoutes={slotRoutes} />} /></Routes>
      </MemoryRouter>,
    );
    const aside = () => document.querySelector('aside')!;
    const content = () => screen.getByRole('main').parentElement!;

    it('does without the sidebar on a wide screen and puts the account menu there', async () => {
      useWebUIContractPages.mockReturnValue({ pages: [], workspaces: [sceneWorkspace('soc_ui', 'SOC 工作区')], loading: false, error: null, refetch: vi.fn() });
      await act(async () => { renderWithSlot('/scenes/suites'); });
      const slot = screen.getByTestId('account-slot');
      // No sidebar on a wide screen, and no room kept for it; a narrow screen keeps its drawer.
      expect(aside()).toHaveClass('lg:hidden');
      expect(content()).not.toHaveClass('lg:pl-[var(--sidebar-width)]');
      expect(within(slot).getByRole('button', { name: /admin/ })).toBeInTheDocument();
      // The menu works from there.
      fireEvent.click(within(slot).getByRole('button', { name: /admin/ }));
      fireEvent.click(await screen.findByRole('menuitem', { name: 'systemConfiguration' }));
      await waitFor(() => expect(activeProbe().textContent).toBe('/settings/preferences'));
      // Any other page has the sidebar, and its account menu, as before.
      expect(aside()).not.toHaveClass('lg:hidden');
      expect(content()).toHaveClass('lg:pl-[var(--sidebar-width)]');
      expect(slot).toBeEmptyDOMElement();
      fireEvent.click(screen.getByRole('button', { name: 'workbench' }));
      await waitFor(() => expect(activeProbe().textContent).toBe('/'));
      expect(aside()).not.toHaveClass('lg:hidden');
      expect(within(aside()).getByRole('button', { name: /admin/ })).toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: 'sceneManagement' }));
      await waitFor(() => expect(activeProbe().textContent).toBe('/scenes/suites'));
      expect(aside()).toHaveClass('lg:hidden');
      expect(within(slot).getByRole('button', { name: /admin/ })).toBeInTheDocument();
    });

    it('keeps one account menu, where it is on screen: a menu left open in the sidebar does not stay open', async () => {
      useWebUIContractPages.mockReturnValue({ pages: [], workspaces: [sceneWorkspace('soc_ui', 'SOC 工作区')], loading: false, error: null, refetch: vi.fn() });
      await act(async () => { renderWithSlot('/scenes/suites'); });
      const slot = screen.getByTestId('account-slot');
      fireEvent.click(screen.getByRole('button', { name: 'workbench' }));
      await waitFor(() => expect(activeProbe().textContent).toBe('/'));
      fireEvent.click(within(aside()).getByRole('button', { name: /admin/ }));
      expect(await screen.findByRole('menuitem', { name: 'systemConfiguration' })).toBeInTheDocument();
      // Back on the scene manager's page (the browser's back, say) with the menu still open.
      fireEvent.click(screen.getByRole('button', { name: 'sceneManagement' }));
      await waitFor(() => expect(activeProbe().textContent).toBe('/scenes/suites'));
      expect(screen.queryByRole('menuitem', { name: 'systemConfiguration' })).not.toBeInTheDocument();
      expect(screen.getAllByRole('button', { name: /admin/ })).toHaveLength(1);
      expect(slot).toContainElement(screen.getByRole('button', { name: /admin/ }));
    });

    it('takes the account menu to the drawer on a narrow screen, and back, closing it on the way', async () => {
      const listeners = new Set<() => void>();
      const wide = {
        matches: true,
        addEventListener: (_type: string, listener: () => void) => { listeners.add(listener); },
        removeEventListener: (_type: string, listener: () => void) => { listeners.delete(listener); },
      };
      const setWide = (value: boolean) => { wide.matches = value; listeners.forEach((listener) => listener()); };
      vi.stubGlobal('matchMedia', (query: string) => (query === '(min-width: 1024px)'
        ? wide
        : { matches: false, addEventListener: () => undefined, removeEventListener: () => undefined }));
      try {
        useWebUIContractPages.mockReturnValue({ pages: [], workspaces: [sceneWorkspace('soc_ui', 'SOC 工作区')], loading: false, error: null, refetch: vi.fn() });
        await act(async () => { renderWithSlot('/scenes/suites'); });
        const slot = screen.getByTestId('account-slot');
        fireEvent.click(within(slot).getByRole('button', { name: /admin/ }));
        expect(await screen.findByRole('menuitem', { name: 'systemConfiguration' })).toBeInTheDocument();
        act(() => setWide(false));
        expect(screen.queryByRole('menuitem', { name: 'systemConfiguration' })).not.toBeInTheDocument();
        expect(slot).toBeEmptyDOMElement();
        expect(within(aside()).getByRole('button', { name: /admin/ })).toBeInTheDocument();
        act(() => setWide(true));
        expect(within(slot).getByRole('button', { name: /admin/ })).toBeInTheDocument();
        expect(within(aside()).queryByRole('button', { name: /admin/ })).not.toBeInTheDocument();
      } finally {
        vi.unstubAllGlobals();
      }
    });

    it('keeps a dialog opened from the account menu open, with what was typed in it, while the menu changes place', async () => {
      function TypedDialog({ onClose }: { onClose: () => void }) {
        const [text, setText] = React.useState('');
        return (
          <div role="dialog" aria-label="licence">
            <input aria-label="applicant" value={text} onChange={(event) => setText(event.target.value)} />
            <button type="button" onClick={onClose}>close</button>
          </div>
        );
      }
      const listeners = new Set<() => void>();
      const wide = {
        matches: true,
        addEventListener: (_type: string, listener: () => void) => { listeners.add(listener); },
        removeEventListener: (_type: string, listener: () => void) => { listeners.delete(listener); },
      };
      const setWide = (value: boolean) => { wide.matches = value; listeners.forEach((listener) => listener()); };
      vi.stubGlobal('matchMedia', (query: string) => (query === '(min-width: 1024px)'
        ? wide
        : { matches: false, addEventListener: () => undefined, removeEventListener: () => undefined }));
      const navItems = registry.navItems as unknown[];
      navItems.push({
        id: 'licence', labelKey: 'licenceItem', href: '/settings/flockspro', icon: () => null, placement: 'accountMenu',
        dialog: { load: async () => ({ default: TypedDialog }) },
      });
      try {
        useWebUIContractPages.mockReturnValue({ pages: [], workspaces: [sceneWorkspace('soc_ui', 'SOC 工作区')], loading: false, error: null, refetch: vi.fn() });
        await act(async () => { renderWithSlot('/scenes/suites'); });
        fireEvent.click(within(screen.getByTestId('account-slot')).getByRole('button', { name: /admin/ }));
        fireEvent.click(await screen.findByRole('menuitem', { name: 'licenceItem' }));
        const typed = () => within(screen.getByRole('dialog', { name: 'licence' })).getByRole('textbox', { name: 'applicant' });
        fireEvent.change(await waitFor(typed), { target: { value: 'jamon' } });
        // Narrow, wide again, another page: the menu moves, the dialog stays as it was.
        act(() => setWide(false));
        expect(typed()).toHaveValue('jamon');
        act(() => setWide(true));
        expect(typed()).toHaveValue('jamon');
        fireEvent.click(screen.getByRole('button', { name: 'workbench' }));
        await waitFor(() => expect(activeProbe().textContent).toBe('/'));
        expect(typed()).toHaveValue('jamon');
        fireEvent.click(within(screen.getByRole('dialog', { name: 'licence' })).getByRole('button', { name: 'close' }));
        expect(screen.queryByRole('dialog', { name: 'licence' })).not.toBeInTheDocument();
      } finally {
        navItems.pop();
        vi.unstubAllGlobals();
      }
    });

    it('keeps the folded sidebar while it lists a workspace no suite ships', async () => {
      useWebUIContractPages.mockReturnValue({ pages: [], workspaces: [sceneWorkspace('dev_ui', '开发中的场景')], loading: false, error: null, refetch: vi.fn() });
      useSceneSuiteUpdates.mockReturnValue({ hasUnseenSuites: false, suites: [] });
      await act(async () => { renderWithSlot('/scenes/suites'); });
      expect(aside()).not.toHaveClass('lg:hidden');
      expect(within(aside()).getByRole('link', { name: '开发中的场景' })).toBeInTheDocument();
      expect(screen.getByTestId('account-slot')).toBeEmptyDOMElement();
    });
  });

  it('offers the pin menu right after the tabs, and only when a scene can be pinned', () => {
    const workspaces = [sceneWorkspace('soc_ui', 'SOC 工作区')];
    useWebUIContractPages.mockReturnValue({ pages: [], workspaces, loading: false, error: null, refetch: vi.fn() });
    const view = renderAt('/');
    const header = document.querySelector('[data-workspace-header]') as HTMLElement;
    const pin = within(header).getByRole('button', { name: 'pinScenes' });
    // Right after the tabs, before the header's own controls.
    expect(screen.getByRole('navigation', { name: 'modules' }).nextElementSibling).toContainElement(pin);
    view.unmount();
    useSceneSuiteUpdates.mockReturnValue({ hasUnseenSuites: false, suites: [] });
    renderAt('/');
    expect(screen.queryByRole('button', { name: 'pinScenes' })).not.toBeInTheDocument();
  });

  it('keeps one scene manager pane when a scene still to configure links into it from the scene management menu', async () => {
    // The menu (beside a scene that is not pinned) links a scene still to configure to the scene
    // manager's workbench; that link must not become a pane of its own, or the manager mounts again
    // (and drops the conversation on screen) whenever the address moves between the two.
    const demo = {
      id: 'demo', name: 'Demo', nameCn: '演示场景', version: '1.0.0', state: 'installed', installed: true,
      enabled: true, navPlacement: 'soc', configured: false, configState: 'unconfigured', canMaintain: true,
      category: '安全运营', hasWebui: false, origin: 'custom', composition: [], locked: false,
    };
    useWebUIContractPages.mockReturnValue({ pages: [], loading: false, error: null, refetch: vi.fn(), workspaces: [sceneWorkspace('board_ui', '看板工作区')] });
    useSceneSuiteUpdates.mockReturnValue({
      hasUnseenSuites: false,
      suites: [demo, { ...demo, id: 'board', nameCn: '看板场景', configured: true, configState: 'validated', hasWebui: true, workspaceId: 'board_ui' }],
    });
    renderAt('/contracts/webui/workspaces/board_ui');
    const sidebar = screen.getByRole('navigation', { name: 'moduleNavigation' });
    fireEvent.click(await within(sidebar).findByRole('link', { name: '演示场景 socNeedsConfig' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/scenes/suites?scene=demo&tab=workbench&detail=overview'));
    const manager = activeProbe();
    fireEvent.click(screen.getByRole('button', { name: 'workbench' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/'));
    fireEvent.click(screen.getByRole('button', { name: 'sceneManagement' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/scenes/suites'));
    expect(activeProbe()).toBe(manager);
  });

  // The scene management menu, beside a scene that is not pinned: the scene manager's own page lists
  // every scene on its cards, and none in its sidebar.
  describe('the scene management sidebar', () => {
    const scene = (id: string, nameCn: string, category: string, over: Record<string, any> = {}) => ({
      id, name: id, nameCn, version: '1.0.0', state: 'installed', installed: true, enabled: true, navPlacement: 'soc',
      configured: true, configState: 'validated', canMaintain: true, category, hasWebui: false, origin: 'custom',
      composition: [], locked: false, ...over,
    });
    // The entries by name; the button that opens a scene in a browser tab of its own has a test of its own.
    const entries = () => Array.from(screen.getByRole('navigation', { name: 'moduleNavigation' }).querySelectorAll('a:not([data-scene-standalone]), button'))
      .map((element) => element.textContent);

    it('lists the manager first, then each category with the number of scenes it lists', async () => {
      useSceneSuiteUpdates.mockReturnValue({
        hasUnseenSuites: false,
        suites: [
          scene('a', '甲', '安全运营'),
          scene('b', '乙', '安全运营', { configured: false, configState: 'unconfigured' }),
          // A scene whose workspace cannot be opened is not listed, and not counted.
          scene('c', '丙', '风险与漏洞', { hasWebui: true, workspaceId: 'c_ui' }),
          scene('d', '丁', '风险与漏洞'),
          // Nothing to fill in, but its check failed: said so, not 待配置.
          scene('e', '戊', '风险与漏洞', { configured: false, configState: 'failed' }),
          // The scene on screen, its pages under it.
          scene('f', '己', '其他', { hasWebui: true, workspaceId: 'f_ui' }),
        ],
      });
      useWebUIContractPages.mockReturnValue({ pages: [], loading: false, error: null, refetch: vi.fn(), workspaces: [sceneWorkspace('f_ui', '己的工作区')] });
      await act(async () => { renderAt('/contracts/webui/workspaces/f_ui'); });
      expect(entries()).toEqual([
        'sceneManagement',
        '安全运营 2', '甲', '乙socNeedsConfig',
        '风险与漏洞 2', '丁', '戊socCheckFailed',
        '其他 1', '己', '己的工作区 概览',
      ]);
      const sidebar = screen.getByRole('navigation', { name: 'moduleNavigation' });
      const category = within(sidebar).getByRole('button', { name: '安全运营 2' });
      // The arrow first, the number last.
      expect(category.firstElementChild?.tagName.toLowerCase()).toBe('svg');
      expect(category.lastElementChild?.textContent).toBe('2');
      expect(category).toHaveAttribute('aria-expanded', 'true');
      fireEvent.click(category);
      expect(category).toHaveAttribute('aria-expanded', 'false');
      expect(within(sidebar).queryByText('甲')).not.toBeInTheDocument();
      expect(within(sidebar).getByText('丁')).toBeInTheDocument();
    });

    it('leaves the scenes out of the workbench sidebar', async () => {
      useSceneSuiteUpdates.mockReturnValue({
        hasUnseenSuites: false,
        suites: [scene('a', '甲', '安全运营'), scene('b', '乙', '安全运营', { configured: false, configState: 'unconfigured' })],
      });
      await act(async () => { renderAt('/'); });
      expect(entries()).toEqual(['flocksHome', 'newChat', 'tasks3', 'workspace']);
    });

    it('lists a scene by its name alone, and by its icon once the sidebar is folded', async () => {
      useSceneSuiteUpdates.mockReturnValue({
        hasUnseenSuites: false,
        suites: [
          scene('a', '甲', '安全运营'), scene('b', '乙', '安全运营', { configured: false, configState: 'unconfigured' }),
          scene('w', '丙', '安全运营', { hasWebui: true, workspaceId: 'w_ui' }),
        ],
      });
      useWebUIContractPages.mockReturnValue({ pages: [], loading: false, error: null, refetch: vi.fn(), workspaces: [sceneWorkspace('w_ui', '丙的工作区')] });
      await act(async () => { renderAt('/contracts/webui/workspaces/w_ui'); });
      const sidebar = screen.getByRole('navigation', { name: 'moduleNavigation' });
      const icon = (element: HTMLElement) => element.querySelector('svg');
      expect(icon(within(sidebar).getByRole('link', { name: 'sceneManagement' }))).not.toBeNull();
      expect(icon(within(sidebar).getByRole('button', { name: '甲' }))).toBeNull();
      expect(icon(within(sidebar).getByRole('link', { name: '乙 socNeedsConfig' }))).toBeNull();
      fireEvent.click(screen.getByRole('button', { name: 'collapseNav' }));
      // Folded, an entry is its icon: one without would be an empty row.
      const folded = Array.from(sidebar.querySelectorAll('a, button')) as HTMLElement[];
      expect(folded).toHaveLength(5);
      for (const entry of folded) expect(icon(entry)).not.toBeNull();
      expect(folded.map((entry) => entry.getAttribute('title'))).toEqual(['sceneManagement', '甲', '乙', '丙', '丙的工作区 概览']);
    });

    it('keeps its place and every entry as it was when the scenes arrive', async () => {
      const tree = () => (
        <MemoryRouter initialEntries={['/contracts/webui/workspaces/x_ui']}>
          <Routes><Route path="/*" element={<Layout contentRoutes={routes} />} /></Routes>
        </MemoryRouter>
      );
      useWebUIContractPages.mockReturnValue({ pages: [], loading: false, error: null, refetch: vi.fn(), workspaces: [sceneWorkspace('x_ui', '乙的工作区')] });
      useSceneSuiteUpdates.mockReturnValue({
        hasUnseenSuites: false,
        suites: [scene('off', '停用的', '安全运营', { enabled: false })],
      });
      let view!: ReturnType<typeof render>;
      await act(async () => { view = render(tree()); });
      // No suite of the list ships the workspace on screen yet.
      expect(entries()).toEqual(['sceneManagement', 'socUncategorized 1', '乙的工作区', '乙的工作区 概览']);
      const sidebar = screen.getByRole('navigation', { name: 'moduleNavigation' });
      const before = Array.from(sidebar.querySelectorAll('a, button'));
      useSceneSuiteUpdates.mockReturnValue({ hasUnseenSuites: false, suites: [scene('a', '甲', '安全运营'), scene('b', '乙', '安全运营', { hasWebui: true, workspaceId: 'x_ui' })] });
      await act(async () => { view.rerender(tree()); });
      expect(entries()).toEqual(['sceneManagement', '安全运营 2', '甲', '乙', '乙的工作区 概览']);
      // The same element, not a new one in its place: one that held the keyboard focus still holds it.
      const after = Array.from(sidebar.querySelectorAll('a, button'));
      expect(after[0]).toBe(before[0]);
    });

    it('counts a scene once while its pages are listed under it', async () => {
      const page = (id: string, title: string, order: number) => ({
        id, title, route: `/contracts/webui/${id}`, icon: 'ShieldCheck', order, enabled: true,
        placement: 'home.after', buildHash: 'r', buildStatus: 'ready', workspaceId: 'board_ui',
      });
      useWebUIContractPages.mockReturnValue({
        pages: [], loading: false, error: null, refetch: vi.fn(),
        workspaces: [sceneWorkspace('board_ui', '看板场景', { navPlacement: 'soc', pages: [page('board-home', '看板', 10), page('board-list', '清单', 20)] })],
      });
      useSceneSuiteUpdates.mockReturnValue({
        hasUnseenSuites: false,
        suites: [scene('board', '看板场景', '安全运营', { hasWebui: true, workspaceId: 'board_ui' })],
      });
      renderAt('/contracts/webui/workspaces/board_ui/board-home');
      await waitFor(() => expect(entries()).toEqual(['sceneManagement', '安全运营 1', '看板场景', '看板', '清单']));
      // A scene that is not pinned opens under scene management, which the header shows.
      expect(screen.getByRole('button', { name: 'sceneManagement' })).toHaveAttribute('aria-current', 'page');
      expect(screen.queryByRole('button', { name: '看板场景' })).not.toBeInTheDocument();
      // The scene by its name alone; its pages, further in, keep their icons.
      const sidebar = screen.getByRole('navigation', { name: 'moduleNavigation' });
      expect(within(sidebar).getByRole('link', { name: '看板场景' }).querySelector('svg')).toBeNull();
      expect(within(sidebar).getByRole('link', { name: '看板' }).querySelector('svg')).not.toBeNull();
    });

    it("lists the links of a scene's own sidebar under it, queries included, when it is not pinned", async () => {
      const page = (id: string, title: string) => ({
        id, title, route: `/contracts/webui/${id}`, icon: 'ShieldCheck', order: 10, enabled: true,
        placement: 'home.after', buildHash: 'r', buildStatus: 'ready', workspaceId: 'code_audit_ui',
      });
      useWebUIContractPages.mockReturnValue({
        pages: [], loading: false, error: null, refetch: vi.fn(),
        workspaces: [sceneWorkspace('code_audit_ui', '代码漏洞审计工作区', {
          defaultPageId: 'audit-home',
          pages: [page('audit-home', '代码审计首页')],
          sections: [
            { id: 'home', label: '首页', flat: true, pageIds: ['audit-home'], defaultPageId: 'audit-home' },
            { id: 'audits', label: '任务列表', flat: true, pageIds: ['audit-home'], defaultPageId: 'audit-home', query: { view: 'audits' } },
          ],
        })],
      });
      useSceneSuiteUpdates.mockReturnValue({
        hasUnseenSuites: false,
        suites: [scene('code-audit', '代码漏洞审计', '安全运营', { hasWebui: true, workspaceId: 'code_audit_ui' })],
      });
      renderAt('/contracts/webui/workspaces/code_audit_ui/audit-home');
      const sidebar = screen.getByRole('navigation', { name: 'moduleNavigation' });
      await waitFor(() => expect(within(sidebar).getByRole('link', { name: '任务列表' }))
        .toHaveAttribute('href', '/contracts/webui/workspaces/code_audit_ui/audit-home?view=audits'));
      expect(within(sidebar).getByRole('link', { name: 'codeAuditProjects' })).toHaveAttribute('href', '/contracts/webui/workspaces/code_audit_ui/audit-home');
      expect(screen.getByRole('button', { name: 'sceneManagement' })).toHaveAttribute('aria-current', 'page');
    });

    it("lists a scene workspace no suite ships (a project's own) with the uncategorized scenes", async () => {
      useWebUIContractPages.mockReturnValue({
        pages: [], loading: false, error: null, refetch: vi.fn(), workspaces: [sceneWorkspace('dev_ui', '开发中的场景')],
      });
      useSceneSuiteUpdates.mockReturnValue({ hasUnseenSuites: false, suites: [scene('a', '甲', '安全运营')] });
      renderAt('/scenes/suites');
      // No card on the scene manager's page shows it: its folded sidebar keeps it, by its icon.
      const sidebar = screen.getByRole('navigation', { name: 'moduleNavigation' });
      const entry = await within(sidebar).findByRole('link', { name: '开发中的场景' });
      expect(sidebar.querySelectorAll('a, button')).toHaveLength(1);
      expect(entry.querySelector('svg')).not.toBeNull();
      fireEvent.click(entry);
      await waitFor(() => expect(activeProbe().textContent).toBe('/contracts/webui/workspaces/dev_ui'));
      await waitFor(() => expect(entries()).toEqual(['sceneManagement', '安全运营 1', '甲', 'socUncategorized 1', '开发中的场景', '开发中的场景 概览']));
      expect(screen.getByRole('button', { name: 'sceneManagement' })).toHaveAttribute('aria-current', 'page');
    });

    it("waits for the scene list before keeping a workspace on the scene manager's folded sidebar", async () => {
      const tree = () => (
        <MemoryRouter initialEntries={['/scenes/suites']}>
          <Routes><Route path="/*" element={<Layout contentRoutes={routes} />} /></Routes>
        </MemoryRouter>
      );
      useWebUIContractPages.mockReturnValue({
        pages: [], loading: false, error: null, refetch: vi.fn(),
        workspaces: [sceneWorkspace('board_ui', '看板工作区'), sceneWorkspace('dev_ui', '开发中的场景')],
      });
      // The workspaces are read, the scenes not yet: no workspace is known to be one no suite ships.
      useSceneSuiteUpdates.mockReturnValue({ hasUnseenSuites: false, suites: [], loading: true });
      let view!: ReturnType<typeof render>;
      await act(async () => { view = render(tree()); });
      const sidebar = screen.getByRole('navigation', { name: 'moduleNavigation' });
      expect(sidebar.querySelectorAll('a, button')).toHaveLength(0);
      useSceneSuiteUpdates.mockReturnValue({
        hasUnseenSuites: false, loading: false,
        suites: [scene('board', '看板场景', '安全运营', { hasWebui: true, workspaceId: 'board_ui' })],
      });
      await act(async () => { view.rerender(tree()); });
      expect(Array.from(sidebar.querySelectorAll('a, button')).map((entry) => entry.getAttribute('title'))).toEqual(['开发中的场景']);
    });

    it('shows every pinned scene as a tab, a fourth one too', () => {
      const workspaces = ['a_ui', 'b_ui', 'c_ui', 'd_ui'].map((id) => sceneWorkspace(id, id));
      useWebUIContractPages.mockReturnValue({ pages: [], loading: false, error: null, refetch: vi.fn(), workspaces });
      useSceneSuiteUpdates.mockReturnValue({ hasUnseenSuites: false, suites: pinnedSuites(workspaces) });
      renderAt('/');
      const menu = screen.getByRole('navigation', { name: 'modules' });
      expect(Array.from(menu.querySelectorAll('[data-header-module]')).map((item) => item.getAttribute('data-header-module')))
        .toEqual(['agent', 'agent-workshop', 'scene:a_ui', 'scene:b_ui', 'scene:c_ui', 'scene:d_ui', 'scene-management']);
    });

    it('shows one tab for a workspace two pinned suites share', async () => {
      useWebUIContractPages.mockReturnValue({
        pages: [], loading: false, error: null, refetch: vi.fn(), workspaces: [sceneWorkspace('shared_ui', '共享工作区')],
      });
      useSceneSuiteUpdates.mockReturnValue({
        hasUnseenSuites: false,
        suites: [
          scene('one', '一', '安全运营', { hasWebui: true, workspaceId: 'shared_ui', pinOrder: 0 }),
          scene('two', '二', '安全运营', { hasWebui: true, workspaceId: 'shared_ui', pinOrder: 1 }),
        ],
      });
      renderAt('/');
      const menu = screen.getByRole('navigation', { name: 'modules' });
      expect(Array.from(menu.querySelectorAll('[data-header-module]')).map((item) => item.getAttribute('data-header-module')))
        .toEqual(['agent', 'agent-workshop', 'scene:shared_ui', 'scene-management']);
    });

    it('opens a pinned scene under its own tab with its own sidebar, without marking it in the menu', async () => {
      const page = (id: string, title: string, order: number) => ({
        id, title, route: `/contracts/webui/${id}`, icon: 'ShieldCheck', order, enabled: true,
        placement: 'home.after', buildHash: 'r', buildStatus: 'ready', workspaceId: 'board_ui',
      });
      useWebUIContractPages.mockReturnValue({
        pages: [], loading: false, error: null, refetch: vi.fn(),
        workspaces: [sceneWorkspace('board_ui', '看板工作区', { navPlacement: 'soc', pages: [page('board-home', '看板', 10)] }), sceneWorkspace('other_ui', '另一个工作区')],
      });
      useSceneSuiteUpdates.mockReturnValue({
        hasUnseenSuites: false,
        suites: [
          scene('board', '看板场景', '安全运营', { hasWebui: true, workspaceId: 'board_ui', pinOrder: 0 }),
          scene('other', '另一个场景', '安全运营', { hasWebui: true, workspaceId: 'other_ui' }),
        ],
      });
      renderAt('/contracts/webui/workspaces/other_ui');
      const sidebar = screen.getByRole('navigation', { name: 'moduleNavigation' });
      const entry = within(sidebar).getByRole('link', { name: '看板场景' });
      // The pin menu of the top navigation tells which scenes are pinned; the menu does not.
      expect(sidebar.querySelector('.lucide-pin')).toBeNull();
      fireEvent.click(entry);
      await waitFor(() => expect(activeProbe().textContent).toBe('/contracts/webui/workspaces/board_ui'));
      expect(screen.getByRole('button', { name: '看板工作区' })).toHaveAttribute('aria-current', 'page');
      expect(screen.getByRole('button', { name: 'sceneManagement' })).not.toHaveAttribute('aria-current');
      expect(within(sidebar).getByRole('link', { name: '看板' })).toBeInTheDocument();
      expect(within(sidebar).queryByRole('link', { name: 'sceneManagement' })).not.toBeInTheDocument();
    });

    it('offers to open a scene that has a workspace in a browser tab of its own, pinned or not', async () => {
      const workspaces = [
        sceneWorkspace('board_ui', '看板工作区'), sceneWorkspace('soc_ui', 'SOC 工作区'), sceneWorkspace('dev_ui', '开发中的场景'),
        sceneWorkspace('b_ui', '乙的工作区'),
      ];
      useWebUIContractPages.mockReturnValue({ pages: [], loading: false, error: null, refetch: vi.fn(), workspaces });
      useSceneSuiteUpdates.mockReturnValue({
        hasUnseenSuites: false,
        suites: [
          scene('board', '看板场景', '安全运营', { hasWebui: true, workspaceId: 'board_ui' }),
          scene('soc', '告警运营', '安全运营', { hasWebui: true, workspaceId: 'soc_ui', pinOrder: 0 }),
          // Nothing to show in a tab of its own: no workspace, or still to configure.
          scene('a', '甲', '安全运营'),
          scene('b', '乙', '安全运营', { hasWebui: true, workspaceId: 'b_ui', configured: false, configState: 'unconfigured' }),
        ],
      });
      await act(async () => { renderAt('/contracts/webui/workspaces/board_ui'); });
      const sidebar = screen.getByRole('navigation', { name: 'moduleNavigation' });
      const opens = Array.from(sidebar.querySelectorAll('a[data-scene-standalone]'));
      expect(opens.map((link) => [link.getAttribute('aria-label'), link.getAttribute('href')])).toEqual([
        ['openSceneStandalone:看板场景', '/contracts/webui/workspaces/board_ui?standalone=1'],
        ['openSceneStandalone:告警运营', '/contracts/webui/workspaces/soc_ui?standalone=1'],
        // A project's own scene workspace, which no suite ships.
        ['openSceneStandalone:开发中的场景', '/contracts/webui/workspaces/dev_ui?standalone=1'],
      ]);
      for (const link of opens) {
        expect(link).toHaveAttribute('target', '_blank');
        expect(link.getAttribute('rel')).toContain('noopener');
        expect(link).toHaveAttribute('title', link.getAttribute('aria-label'));
      }
      // The scenes with nothing to show keep their own entry, and get no button.
      expect(within(sidebar).getByRole('button', { name: '甲' })).toBeInTheDocument();
      expect(within(sidebar).getByRole('link', { name: '乙 socNeedsConfig' })).toHaveAttribute('href', '/scenes/suites?scene=b&tab=workbench&detail=overview');
      expect(within(sidebar).queryByRole('link', { name: /^openSceneStandalone:[甲乙]/ })).not.toBeInTheDocument();
      // Next to the scene's own entry, which still opens the scene here; never inside it.
      const entry = within(sidebar).getByRole('link', { name: '看板场景' });
      expect(entry).toHaveAttribute('href', '/contracts/webui/workspaces/board_ui');
      expect(entry).not.toHaveAttribute('target');
      expect(entry.nextElementSibling).toBe(opens[0]);
      const pinnedEntry = within(sidebar).getByRole('link', { name: '告警运营' });
      expect(pinnedEntry.nextElementSibling).toBe(opens[1]);
      // Always in sight, pinned or not, with the room for it kept at the end of the entry; no pin mark in its place.
      for (const link of opens) {
        expect(link).not.toHaveClass('opacity-0');
        expect(link).not.toHaveClass('pointer-events-none');
      }
      for (const scene of [entry, pinnedEntry]) expect(scene).toHaveClass('pr-9');
      expect(sidebar.querySelector('.lucide-pin')).toBeNull();
      // Folded, an entry is its icon alone.
      fireEvent.click(screen.getByRole('button', { name: 'collapseNav' }));
      expect(sidebar.querySelector('[data-scene-standalone]')).toBeNull();
      // On the scene manager's page the buttons are on the scenes' cards: its sidebar has none.
      fireEvent.click(screen.getByRole('button', { name: 'expandNav' }));
      fireEvent.click(within(sidebar).getByRole('link', { name: 'sceneManagement' }));
      await waitFor(() => expect(activeProbe().textContent).toBe('/scenes/suites'));
      expect(sidebar.querySelector('[data-scene-standalone]')).toBeNull();
    });

    it('keeps that button on the scene that is open in the menu, its pages listed under it', async () => {
      const workspaces = [sceneWorkspace('board_ui', '看板工作区'), sceneWorkspace('other_ui', '另一个工作区')];
      useWebUIContractPages.mockReturnValue({ pages: [], loading: false, error: null, refetch: vi.fn(), workspaces });
      useSceneSuiteUpdates.mockReturnValue({
        hasUnseenSuites: false,
        suites: [
          scene('board', '看板场景', '安全运营', { hasWebui: true, workspaceId: 'board_ui' }),
          scene('other', '另一个场景', '安全运营', { hasWebui: true, workspaceId: 'other_ui' }),
        ],
      });
      await act(async () => { renderAt('/contracts/webui/workspaces/board_ui/board_ui-overview'); });
      const sidebar = screen.getByRole('navigation', { name: 'moduleNavigation' });
      // Its pages are listed under it: the button stays, and the entry keeps the room for it.
      expect(within(sidebar).getByRole('link', { name: '看板工作区 概览' })).toBeInTheDocument();
      const open = within(sidebar).getByRole('link', { name: 'openSceneStandalone:看板场景' });
      expect(open).not.toHaveClass('opacity-0');
      expect(open).not.toHaveClass('pointer-events-none');
      expect(within(sidebar).getByRole('link', { name: '看板场景' })).toHaveClass('pr-9');
      expect(within(sidebar).getByRole('link', { name: 'openSceneStandalone:另一个场景' })).not.toHaveClass('opacity-0');
    });

    it('keeps the other folding headers of the sidebar as they were, without a number', async () => {
      useWebUIContractPages.mockReturnValue({
        pages: [], loading: false, error: null, refetch: vi.fn(),
        workspaces: [sceneWorkspace('soc_ui', 'SOC 工作区', {
          pages: [{
            id: 'soc-alerts', title: '告警列表', route: '/contracts/webui/soc-alerts', icon: 'ShieldCheck', order: 10, enabled: true,
            placement: 'home.after', buildHash: 'r', buildStatus: 'ready', workspaceId: 'soc_ui',
          }],
          sections: [{ id: 'ops', label: '运营', pageIds: ['soc-alerts'] }],
        })],
      });
      renderAt('/');
      fireEvent.click(screen.getByRole('button', { name: 'SOC 工作区' }));
      const sidebar = screen.getByRole('navigation', { name: 'moduleNavigation' });
      const header = await within(sidebar).findByRole('button', { name: '运营' });
      expect(header.textContent).toBe('运营');
      expect(header.lastElementChild?.tagName.toLowerCase()).toBe('svg');
    });
  });

  describe('a browser tab opened for one scene', () => {
    const page = (workspaceId: string, id: string, title: string, order: number) => ({
      id, title, route: `/contracts/webui/${id}`, icon: 'ShieldCheck', order, enabled: true,
      placement: 'home.after', buildHash: 'r', buildStatus: 'ready', workspaceId,
    });
    const suite = (id: string, nameCn: string, workspaceId: string, over: Record<string, any> = {}) => ({
      id, name: id, nameCn, version: '1.0.0', state: 'installed', installed: true, enabled: true, navPlacement: 'soc',
      configured: true, configState: 'validated', canMaintain: true, category: '安全运营', hasWebui: true, workspaceId,
      origin: 'custom', composition: ['WebUI'], locked: false, ...over,
    });
    const sidebarEntries = () => Array.from(screen.getByRole('navigation', { name: 'moduleNavigation' }).querySelectorAll('a:not([data-scene-standalone]), button'))
      .map((element) => element.textContent);
    const lastPageTitle = () => productNameContextValue.setPageTitle.mock.calls.at(-1)?.[0];

    beforeEach(() => {
      useWebUIContractPages.mockReturnValue({
        pages: [], loading: false, error: null, refetch: vi.fn(),
        workspaces: [
          sceneWorkspace('board_ui', '看板工作区', { pages: [page('board_ui', 'board-home', '看板', 10), page('board_ui', 'board-list', '清单', 20)] }),
          sceneWorkspace('soc_ui', 'SOC 工作区'),
          sceneWorkspace('other_ui', '另一个工作区'),
        ],
      });
      useSceneSuiteUpdates.mockReturnValue({
        hasUnseenSuites: false,
        // The scene of this tab is not pinned; another one is.
        suites: [suite('board', '看板场景', 'board_ui'), suite('soc', '告警运营', 'soc_ui', { pinOrder: 0 }), suite('other', '另一个场景', 'other_ui')],
      });
      sessionStorage.setItem('flocks_layout_standalone_scene', 'board_ui');
    });

    it('shows the scene with its own sidebar and without the module tabs', async () => {
      await act(async () => { renderAt('/contracts/webui/workspaces/board_ui/board-home'); });
      // The sidebar a pinned scene has under its tab, though this scene is not pinned.
      expect(sidebarEntries()).toEqual(['看板', '清单']);
      const sidebar = screen.getByRole('navigation', { name: 'moduleNavigation' });
      expect(within(sidebar).getByRole('link', { name: '看板' })).toHaveAttribute('aria-current', 'page');
      const header = document.querySelector('[data-workspace-header]') as HTMLElement;
      expect(screen.queryByRole('navigation', { name: 'modules' })).not.toBeInTheDocument();
      expect(header.querySelector('[data-header-module]')).toBeNull();
      expect(within(header).queryByRole('button', { name: 'pinScenes' })).not.toBeInTheDocument();
      // The rest of the header stays: the product, and its own controls.
      expect(within(header).getByRole('link', { name: 'Flocks' })).toHaveAttribute('href', '/');
      const controls = ['language', 'theme', 'notifications', 'help'];
      expect(Array.from(header.querySelectorAll('button[aria-label]'))
        .map((element) => element.getAttribute('aria-label'))
        .filter((label) => controls.includes(label!))).toEqual(controls);
      // The account menu too, as under any sidebar.
      expect(document.querySelector('aside')).toHaveTextContent('admin');
      // With no tab to name the scene, the browser tab's title does.
      expect(lastPageTitle()).toBe('看板工作区');
      // The scene's own links stay in the scene, on its own.
      fireEvent.click(within(sidebar).getByRole('link', { name: '清单' }));
      await waitFor(() => expect(activeProbe().textContent).toBe('/contracts/webui/workspaces/board_ui/board-list'));
      expect(screen.queryByRole('navigation', { name: 'modules' })).not.toBeInTheDocument();
      expect(sidebarEntries()).toEqual(['看板', '清单']);
    });

    it('hides the module tabs from the first frame, before the scenes are read', async () => {
      useWebUIContractPages.mockReturnValue({ pages: [], workspaces: [], loading: true, error: null, refetch: vi.fn() });
      useSceneSuiteUpdates.mockReturnValue({ hasUnseenSuites: false, suites: [], loading: true });
      await act(async () => { renderAt('/contracts/webui/workspaces/board_ui'); });
      expect(screen.queryByRole('navigation', { name: 'modules' })).not.toBeInTheDocument();
      expect(sidebarEntries()).toEqual([]);
    });

    it('brings the module tabs back on a page outside the scene, and hides them again on the way back', async () => {
      // Scene management was left on another scene, one that is not pinned.
      localStorage.setItem('flocks_layout_workspace_paths', JSON.stringify({ 'scene-management': '/contracts/webui/workspaces/other_ui' }));
      await act(async () => { renderAt('/contracts/webui/workspaces/board_ui/board-home'); });
      expect(screen.queryByRole('navigation', { name: 'modules' })).not.toBeInTheDocument();
      // The account menu leads out of the scene: without the tabs there would be no way on from there.
      fireEvent.click(screen.getByRole('button', { name: /admin/ }));
      fireEvent.click(await screen.findByRole('menuitem', { name: 'systemConfiguration' }));
      await waitFor(() => expect(activeProbe().textContent).toMatch(/^\/settings/));
      const menu = screen.getByRole('navigation', { name: 'modules' });
      expect(lastPageTitle()).toBeNull();
      // Another scene opens as in any tab: under scene management when it is not pinned.
      fireEvent.click(within(menu).getByRole('button', { name: 'sceneManagement' }));
      await waitFor(() => expect(activeProbe().textContent).toBe('/contracts/webui/workspaces/other_ui'));
      const sidebar = screen.getByRole('navigation', { name: 'moduleNavigation' });
      expect(within(menu).getByRole('button', { name: 'sceneManagement' })).toHaveAttribute('aria-current', 'page');
      expect(sidebarEntries()).toContain('sceneManagement');
      // Back in the scene of this tab: on its own again.
      fireEvent.click(within(sidebar).getByRole('link', { name: '看板场景' }));
      await waitFor(() => expect(activeProbe().textContent).toBe('/contracts/webui/workspaces/board_ui'));
      expect(screen.queryByRole('navigation', { name: 'modules' })).not.toBeInTheDocument();
      expect(sidebarEntries()).toEqual(['看板', '清单']);
      expect(lastPageTitle()).toBe('看板工作区');
    });

    it('keeps the module tabs over a pinned scene that is not the one of this tab', async () => {
      await act(async () => { renderAt('/contracts/webui/workspaces/soc_ui'); });
      const menu = screen.getByRole('navigation', { name: 'modules' });
      expect(within(menu).getByRole('button', { name: 'SOC 工作区' })).toHaveAttribute('aria-current', 'page');
      expect(lastPageTitle()).toBeNull();
    });

    it('opens the scene the usual way in a tab that was not opened for it', async () => {
      sessionStorage.clear();
      await act(async () => { renderAt('/contracts/webui/workspaces/board_ui/board-home'); });
      const menu = screen.getByRole('navigation', { name: 'modules' });
      expect(within(menu).getByRole('button', { name: 'sceneManagement' })).toHaveAttribute('aria-current', 'page');
      expect(sidebarEntries()).toEqual(['sceneManagement', '安全运营 3', '看板场景', '看板', '清单', '告警运营', '另一个场景']);
      expect(lastPageTitle()).toBeNull();
    });

    it('does not show a workspace of the workbench on its own', async () => {
      useWebUIContractPages.mockReturnValue({
        pages: [], loading: false, error: null, refetch: vi.fn(),
        workspaces: [sceneWorkspace('board_ui', '看板工作区', { placement: 'aiWorkbench' })],
      });
      useSceneSuiteUpdates.mockReturnValue({ hasUnseenSuites: false, suites: [] });
      await act(async () => { renderAt('/contracts/webui/workspaces/board_ui/board_ui-overview'); });
      expect(within(screen.getByRole('navigation', { name: 'modules' })).getByRole('button', { name: 'workbench' })).toHaveAttribute('aria-current', 'page');
    });
  });

  it.each(['missing', 'disabled', 'locked', 'loading'])('hides SOC but keeps scene management when the SOC suite is %s', async (state) => {
    useWebUIContractPages.mockReturnValue({
      pages: [], loading: state === 'loading', error: null, refetch: vi.fn(),
      workspaces: state === 'missing' || state === 'loading' ? [] : [sceneWorkspace('soc_ui', 'SOC 工作区', {
        enabled: state !== 'disabled', locked: state === 'locked',
      })],
    });
    renderAt('/');
    const menu = screen.getByRole('navigation', { name: 'modules' });
    expect(within(menu).queryByRole('button', { name: 'socWorkspace' })).not.toBeInTheDocument();
    expect(within(menu).queryByRole('button', { name: 'SOC 工作区' })).not.toBeInTheDocument();
    fireEvent.click(within(menu).getByRole('button', { name: 'sceneManagement' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/scenes/suites'));
    expect(screen.queryByRole('heading', { name: 'moreScenes' })).not.toBeInTheDocument();
    expect(within(menu).getByRole('button', { name: 'sceneManagement' })).toHaveAttribute('aria-current', 'page');
    // Its page folds the sidebar, which lists nothing there.
    expect(screen.getByRole('navigation', { name: 'moduleNavigation' }).querySelectorAll('a, button')).toHaveLength(0);
  });

  it('drops SOC from the header but keeps scene management after all installed scenes are removed', async () => {
    useWebUIContractPages.mockReturnValue({
      pages: [], loading: false, error: null, refetch: vi.fn(),
      workspaces: [sceneWorkspace('soc_ui', 'SOC 工作区'), sceneWorkspace('code_audit_ui', '代码漏洞审计工作区'), sceneWorkspace('ai_redteam_ui', 'AI 渗透')],
    });
    const view = renderAt('/scenes/suites');
    expect(screen.getByRole('button', { name: 'SOC 工作区' })).toBeInTheDocument();
    useWebUIContractPages.mockReturnValue({ pages: [], workspaces: [], loading: false, error: null, refetch: vi.fn() });
    fireEvent.click(screen.getByRole('button', { name: 'workbench' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/'));
    expect(screen.queryByRole('button', { name: 'SOC 工作区' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'socWorkspace' })).not.toBeInTheDocument();
    view.unmount();
    renderAt('/scenes/suites');
    expect(screen.queryByRole('button', { name: 'socWorkspace' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'sceneManagement' })).toHaveAttribute('aria-current', 'page');
  });

  it('switches to a scene directly from the module bar', async () => {
    useWebUIContractPages.mockReturnValue({
      pages: [], workspaces: [sceneWorkspace('soc_ui', 'SOC 工作区')], loading: false, error: null, refetch: vi.fn(),
    });
    renderAt('/');
    fireEvent.click(screen.getByRole('button', { name: 'SOC 工作区' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/contracts/webui/workspaces/soc_ui'));
  });

  it('separates code audit from SOC alert operations and restores its original page routes', async () => {
    const page = (workspaceId: string, id: string, title: string) => ({
      id, title, route: `/contracts/webui/${id}`, icon: 'ShieldCheck', order: 10, enabled: true,
      placement: 'home.after', buildHash: 'r', buildStatus: 'ready', workspaceId,
    });
    useWebUIContractPages.mockReturnValue({
      pages: [], loading: false, error: null, refetch: vi.fn(),
      workspaces: [
        sceneWorkspace('soc_ui', 'SOC 工作区', {
          pages: [page('soc_ui', 'soc-dashboard', '态势总览'), page('soc_ui', 'soc-alerts', '告警列表'), page('soc_ui', 'soc-extra', '其他页面')],
          sections: [
            { id: 'posture', label: '态势', pageIds: ['soc-dashboard'] },
            { id: 'operations', label: '告警运营', pageIds: ['soc-alerts'] },
            { id: 'other', label: '其他', pageIds: ['soc-extra'] },
          ],
        }),
        sceneWorkspace('code_audit_ui', '代码漏洞审计工作区', {
          pages: [page('code_audit_ui', 'audit-home', '代码审计首页'), page('code_audit_ui', 'audit-report', '报告中心')],
          sections: [
            { id: 'home', label: '首页', flat: true, pageIds: ['audit-home'] },
            { id: 'audits', label: '任务列表', flat: true, pageIds: ['audit-home'], query: { view: 'audits' } },
            { id: 'reports', label: '报告', pageIds: ['audit-report'] },
          ],
        }),
      ],
    });
    const path = '/contracts/webui/workspaces/code_audit_ui/audit-home?view=audits';
    const view = renderAt(path);
    expect(screen.getByRole('button', { name: 'SOC 工作区' })).not.toHaveAttribute('aria-current');
    expect(screen.getByRole('button', { name: '代码漏洞审计工作区' })).toHaveAttribute('aria-current', 'page');
    const sidebar = screen.getByRole('navigation', { name: 'moduleNavigation' });
    expect(within(sidebar).getAllByRole('heading').map((heading) => heading.textContent)).toEqual(['报告']);
    expect(within(sidebar).getByRole('link', { name: 'codeAuditProjects' })).toHaveAttribute('href', '/contracts/webui/workspaces/code_audit_ui/audit-home');
    expect(within(sidebar).getByRole('link', { name: '任务列表' })).toHaveAttribute('href', path);
    expect(within(sidebar).getByRole('link', { name: '任务列表' })).toHaveAttribute('aria-current', 'page');
    expect(within(sidebar).getByRole('link', { name: '报告中心' })).toHaveAttribute('href', '/contracts/webui/workspaces/code_audit_ui/audit-report');
    fireEvent.click(within(sidebar).getByRole('button', { name: '报告' }));
    expect(within(sidebar).queryByRole('link', { name: '报告中心' })).not.toBeInTheDocument();
    expect(within(sidebar).getByRole('link', { name: '任务列表' })).toBeInTheDocument();
    expect(within(sidebar).queryByRole('link', { name: '告警列表' })).not.toBeInTheDocument();
    fireEvent.click(within(sidebar).getByRole('button', { name: '报告' }));
    fireEvent.click(screen.getByRole('button', { name: 'SOC 工作区' }));
    expect(within(sidebar).getAllByRole('heading').map((heading) => heading.textContent)).toEqual(['态势', '告警运营', '其他']);
    expect(within(sidebar).getByRole('link', { name: '告警列表' })).toBeInTheDocument();
    expect(within(sidebar).queryByRole('link', { name: '任务列表' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'workbench' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/'));
    // A new page load opens the audit module at its own page, not the task list it was left on.
    view.unmount();
    renderAt('/');
    fireEvent.click(screen.getByRole('button', { name: '代码漏洞审计工作区' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/contracts/webui/workspaces/code_audit_ui'));
    expect(screen.getByRole('link', { name: '任务列表' })).not.toHaveAttribute('aria-current');
  });

  it.each([{ enabled: false }, { locked: true }])('keeps unavailable code-audit pages out of SOC: %s', async (state) => {
    useWebUIContractPages.mockReturnValue({
      pages: [], loading: false, error: null, refetch: vi.fn(),
      workspaces: [sceneWorkspace('soc_ui', 'SOC 工作区'), sceneWorkspace('code_audit_ui', '代码漏洞审计工作区', state)],
    });
    renderAt('/contracts/webui/workspaces/code_audit_ui/code_audit_ui-overview');
    await waitFor(() => expect(activeProbe().textContent).toBe('/scenes/suites'));
    fireEvent.click(screen.getByRole('button', { name: 'SOC 工作区' }));
    fireEvent.click(screen.getByRole('link', { name: 'SOC 工作区 概览' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/contracts/webui/workspaces/soc_ui/soc_ui-overview'));
    expect(screen.queryByRole('button', { name: 'codeAudit' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '代码漏洞审计工作区' })).not.toBeInTheDocument();
  });

  it('shows code audit as its own module without the alert suite', async () => {
    const page = (id: string, title: string) => ({
      id, title, route: `/contracts/webui/${id}`, icon: 'ShieldCheck', order: 10, enabled: true,
      placement: 'home.after', buildHash: 'r', buildStatus: 'ready', workspaceId: 'code_audit_ui',
    });
    useWebUIContractPages.mockReturnValue({
      pages: [], loading: false, error: null, refetch: vi.fn(),
      workspaces: [sceneWorkspace('code_audit_ui', '代码漏洞审计工作区', {
        defaultPageId: 'audit-home',
        pages: [page('audit-home', '代码审计首页'), page('audit-report', '报告中心')],
        sections: [
          { id: 'home', label: '首页', flat: true, icon: 'Home', pageIds: ['audit-home'], defaultPageId: 'audit-home' },
          { id: 'audits', label: '任务列表', flat: true, icon: 'ListTodo', pageIds: ['audit-home'], defaultPageId: 'audit-home', query: { view: 'audits' } },
          { id: 'reports', label: '报告', pageIds: ['audit-report'], defaultPageId: 'audit-report' },
        ],
      })],
    });
    renderAt('/contracts/webui/workspaces/code_audit_ui/audit-home?view=audits');
    const home = await screen.findByRole('link', { name: 'codeAuditProjects' });
    const tasks = screen.getByRole('link', { name: '任务列表' });
    expect(home).toHaveAttribute('href', '/contracts/webui/workspaces/code_audit_ui/audit-home');
    expect(tasks).toHaveAttribute('href', '/contracts/webui/workspaces/code_audit_ui/audit-home?view=audits');
    expect(tasks).toHaveAttribute('aria-current', 'page');
    expect(home).not.toHaveAttribute('aria-current');
    // Flat sections have no group header and do not repeat the page title.
    expect(screen.queryByRole('button', { name: '首页' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '任务列表' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: '代码审计首页' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '代码漏洞审计工作区' })).toHaveAttribute('aria-current', 'page');
    expect(screen.queryByRole('button', { name: 'socWorkspace' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'codeAudit' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '报告' })).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByRole('link', { name: '报告中心' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'sceneManagement' })).toBeInTheDocument();
    await waitFor(() => expect(activeProbe().textContent).toBe('/contracts/webui/workspaces/code_audit_ui/audit-home?view=audits'));
  });

  it.each(['uninstalled', 'disabled', 'locked'])('keeps the active audit page as its own module when the alert suite becomes %s', async (state) => {
    const audit = sceneWorkspace('code_audit_ui', '代码漏洞审计工作区');
    const nav = {
      pages: [], loading: false, error: null, refetch: vi.fn(),
      workspaces: [sceneWorkspace('soc_ui', 'SOC 工作区'), audit],
    };
    useWebUIContractPages.mockReturnValue(nav);
    const path = `${audit.route}/code_audit_ui-overview`;
    const view = renderAt(path);
    nav.workspaces = state === 'uninstalled' ? [audit] : [sceneWorkspace('soc_ui', 'SOC 工作区', {
      enabled: state !== 'disabled', locked: state === 'locked',
    }), audit];
    // A navigation refresh while the code-audit page is open must not redirect it.
    view.rerender(
      <MemoryRouter initialEntries={[path]}>
        <Routes><Route path="/*" element={<Layout contentRoutes={routes} />} /></Routes>
      </MemoryRouter>,
    );
    await waitFor(() => expect(screen.getByRole('button', { name: '代码漏洞审计工作区' })).toHaveAttribute('aria-current', 'page'));
    expect(activeProbe().textContent).toBe(path);
    expect(screen.getByRole('link', { name: '代码漏洞审计工作区 概览' })).toHaveAttribute('aria-current', 'page');
    expect(screen.getByRole('button', { name: 'sceneManagement' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'SOC 工作区' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'socWorkspace' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'workbench' }));
    fireEvent.click(screen.getByRole('button', { name: '代码漏洞审计工作区' }));
    await waitFor(() => expect(activeProbe().textContent).toBe(path));
  });

  it.each([
    { from: 'both suites', to: 'code audit alone', before: true, after: false },
    { from: 'code audit alone', to: 'both suites', before: false, after: true },
  ])('returns to the independent audit page when available suites change from $from to $to', async ({ before, after }) => {
    const audit = sceneWorkspace('code_audit_ui', '代码漏洞审计工作区');
    const soc = sceneWorkspace('soc_ui', 'SOC 工作区');
    const nav = { pages: [], loading: false, error: null, refetch: vi.fn(), workspaces: before ? [soc, audit] : [audit] };
    useWebUIContractPages.mockReturnValue(nav);
    const path = `${audit.route}/code_audit_ui-overview?view=audits`;
    const view = renderAt(path);
    await waitFor(() => expect(activeProbe().textContent).toBe(path));
    fireEvent.click(screen.getByRole('button', { name: 'workbench' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/'));
    nav.workspaces = after ? [soc, audit] : [{ ...soc, enabled: false }, audit];
    view.rerender(
      <MemoryRouter initialEntries={[path]}>
        <Routes><Route path="/*" element={<Layout contentRoutes={routes} />} /></Routes>
      </MemoryRouter>,
    );
    fireEvent.click(screen.getByRole('button', { name: '代码漏洞审计工作区' }));
    await waitFor(() => expect(activeProbe().textContent).toBe(path));
  });

  it('keeps the latest audit page independent while SOC is disabled and re-enabled', async () => {
    const page = (id: string, title: string) => ({
      id, title, route: `/contracts/webui/${id}`, icon: 'ShieldCheck', order: 10, enabled: true,
      placement: 'home.after', buildHash: 'r', buildStatus: 'ready', workspaceId: 'code_audit_ui',
    });
    const audit = sceneWorkspace('code_audit_ui', '代码漏洞审计工作区', {
      defaultPageId: 'audit-home',
      pages: [page('audit-home', '代码审计首页')],
      sections: [
        { id: 'home', label: '首页', flat: true, pageIds: ['audit-home'], defaultPageId: 'audit-home' },
        { id: 'audits', label: '任务列表', flat: true, pageIds: ['audit-home'], defaultPageId: 'audit-home', query: { view: 'audits' } },
      ],
    });
    const soc = sceneWorkspace('soc_ui', 'SOC 工作区');
    const nav = { pages: [], loading: false, error: null, refetch: vi.fn(), workspaces: [soc, audit] };
    useWebUIContractPages.mockReturnValue(nav);
    const home = `${audit.route}/audit-home`;
    const tasks = `${audit.route}/audit-home?view=audits`;
    const view = renderAt(home);
    const rerenderNav = (workspaces: any[]) => {
      nav.workspaces = workspaces;
      view.rerender(
        <MemoryRouter initialEntries={[home]}>
          <Routes><Route path="/*" element={<Layout contentRoutes={routes} />} /></Routes>
        </MemoryRouter>,
      );
    };
    await waitFor(() => expect(activeProbe().textContent).toBe(home));
    fireEvent.click(screen.getByRole('button', { name: 'workbench' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/'));

    // SOC off: the audit module keeps its own last page, then moves on.
    rerenderNav([{ ...soc, enabled: false }, audit]);
    fireEvent.click(screen.getByRole('button', { name: '代码漏洞审计工作区' }));
    await waitFor(() => expect(activeProbe().textContent).toBe(home));
    fireEvent.click(screen.getByRole('link', { name: '任务列表' }));
    await waitFor(() => expect(activeProbe().textContent).toBe(tasks));
    fireEvent.click(screen.getByRole('button', { name: 'workbench' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/'));

    // SOC back: its entry stays separate while audit keeps the newer task page.
    rerenderNav([soc, audit]);
    fireEvent.click(screen.getByRole('button', { name: 'SOC 工作区' }));
    await waitFor(() => expect(activeProbe().textContent).toBe(soc.route));
    fireEvent.click(screen.getByRole('button', { name: '代码漏洞审计工作区' }));
    await waitFor(() => expect(activeProbe().textContent).toBe(tasks));
    fireEvent.click(screen.getByRole('link', { name: 'codeAuditProjects' }));
    await waitFor(() => expect(activeProbe().textContent).toBe(home));
    fireEvent.click(screen.getByRole('button', { name: 'workbench' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/'));

    // SOC off again: audit still returns to its own most recently visited page.
    rerenderNav([{ ...soc, enabled: false }, audit]);
    fireEvent.click(screen.getByRole('button', { name: '代码漏洞审计工作区' }));
    await waitFor(() => expect(activeProbe().textContent).toBe(home));
  });

  it('takes the project list entry from a project back to the list, while switching entries still reopens the project', async () => {
    const page = (id: string, title: string) => ({
      id, title, route: `/contracts/webui/${id}`, icon: 'ShieldCheck', order: 10, enabled: true,
      placement: 'home.after', buildHash: 'r', buildStatus: 'ready', workspaceId: 'code_audit_ui',
    });
    useWebUIContractPages.mockReturnValue({
      pages: [], loading: false, error: null, refetch: vi.fn(),
      workspaces: [sceneWorkspace('code_audit_ui', '代码漏洞审计工作区', {
        defaultPageId: 'audit-home',
        pages: [page('audit-home', '代码审计首页')],
        sections: [
          { id: 'home', label: '首页', flat: true, pageIds: ['audit-home'], defaultPageId: 'audit-home' },
          { id: 'audits', label: '任务列表', flat: true, pageIds: ['audit-home'], defaultPageId: 'audit-home', query: { view: 'audits' } },
        ],
      })],
    });
    const list = '/contracts/webui/workspaces/code_audit_ui/audit-home';
    const project = `${list}?view=project&project_id=p1&scan_id=s1&mode=report`;
    const tasks = `${list}?view=audits`;
    renderAt(project);
    await waitFor(() => expect(activeProbe().textContent).toBe(project));
    const projects = () => screen.getByRole('link', { name: 'codeAuditProjects' });
    expect(projects()).toHaveAttribute('aria-current', 'page');
    expect(projects()).toHaveAttribute('href', list);

    // Another entry and back: the project is still where it was left.
    fireEvent.click(screen.getByRole('link', { name: '任务列表' }));
    await waitFor(() => expect(activeProbe().textContent).toBe(tasks));
    expect(projects()).toHaveAttribute('href', project);
    fireEvent.click(projects());
    await waitFor(() => expect(activeProbe().textContent).toBe(project));

    // The entry already on screen: back to the project list.
    fireEvent.click(projects());
    await waitFor(() => expect(activeProbe().textContent).toBe(list));
    expect(projects()).toHaveAttribute('aria-current', 'page');
  });

  function codeAuditWorkspace() {
    const page = (id: string, title: string) => ({
      id, title, route: `/contracts/webui/${id}`, icon: 'ShieldCheck', order: 10, enabled: true,
      placement: 'home.after', buildHash: 'r', buildStatus: 'ready', workspaceId: 'code_audit_ui',
    });
    return sceneWorkspace('code_audit_ui', '代码漏洞审计工作区', {
      defaultPageId: 'audit-home',
      pages: [page('audit-home', '代码审计首页')],
      sections: [
        { id: 'home', label: '首页', flat: true, pageIds: ['audit-home'], defaultPageId: 'audit-home' },
        { id: 'audits', label: '任务列表', flat: true, pageIds: ['audit-home'], defaultPageId: 'audit-home', query: { view: 'audits' } },
      ],
    });
  }

  it('opens the code audit module at its own page after a reload, and where it was left within a load', async () => {
    const audit = codeAuditWorkspace();
    const soc = sceneWorkspace('soc_ui', 'SOC 工作区');
    useWebUIContractPages.mockReturnValue({ pages: [], loading: false, error: null, refetch: vi.fn(), workspaces: [soc, audit] });
    const project = `${audit.route}/audit-home?view=project&project_id=p1&scan_id=s1`;
    const socPage = `${soc.route}/soc_ui-overview?severity=high`;

    // Left on a project in an earlier load: the audit module starts over, SOC keeps its page.
    localStorage.setItem('flocks_layout_workspace_paths', JSON.stringify({ 'scene:soc_ui': socPage, 'scene:code_audit_ui': project }));
    const first = renderAt('/');
    fireEvent.click(screen.getByRole('button', { name: '代码漏洞审计工作区' }));
    await waitFor(() => expect(activeProbe().textContent).toBe(audit.route));
    fireEvent.click(screen.getByRole('button', { name: 'SOC 工作区' }));
    await waitFor(() => expect(activeProbe().textContent).toBe(socPage));
    first.unmount();

    // Within one load, switching away and back still returns to the project.
    const second = renderAt(project);
    await waitFor(() => expect(activeProbe().textContent).toBe(project));
    fireEvent.click(screen.getByRole('button', { name: 'workbench' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/'));
    fireEvent.click(screen.getByRole('button', { name: '代码漏洞审计工作区' }));
    await waitFor(() => expect(activeProbe().textContent).toBe(project));
    second.unmount();

    // The next load starts over again.
    renderAt('/');
    fireEvent.click(screen.getByRole('button', { name: '代码漏洞审计工作区' }));
    await waitFor(() => expect(activeProbe().textContent).toBe(audit.route));
  });

  it('starts the code audit entries at their own pages after a reload, and where they were left within a load', async () => {
    openTabsHook.real = true;
    const audit = codeAuditWorkspace();
    useWebUIContractPages.mockReturnValue({ pages: [], loading: false, error: null, refetch: vi.fn(), workspaces: [audit] });
    const list = `${audit.route}/audit-home`;
    const tasks = `${list}?view=audits`;
    const project = `${list}?view=project&project_id=p1&scan_id=s1`;
    const task = `${tasks}&scan_id=s2&mode=report`;
    const projects = () => screen.getByRole('link', { name: 'codeAuditProjects' });
    const taskList = () => screen.getByRole('link', { name: '任务列表' });

    // Entries left on a project and a task in an earlier load open their own lists.
    localStorage.setItem('flocks_layout_open_tabs', JSON.stringify([{ href: '/', path: '/' }, { href: list, path: project }, { href: tasks, path: task }]));
    const first = renderAt('/');
    fireEvent.click(screen.getByRole('button', { name: '代码漏洞审计工作区' }));
    await waitFor(() => expect(activeProbe().textContent).toBe(audit.route));
    expect(projects()).toHaveAttribute('href', list);
    expect(taskList()).toHaveAttribute('href', tasks);
    fireEvent.click(taskList());
    await waitFor(() => expect(activeProbe().textContent).toBe(tasks));
    first.unmount();

    // Within one load, the task list entry reopens the task it was left on.
    const second = renderAt(task);
    await waitFor(() => expect(activeProbe().textContent).toBe(task));
    fireEvent.click(projects());
    await waitFor(() => expect(activeProbe().textContent).toBe(list));
    expect(taskList()).toHaveAttribute('href', task);
    fireEvent.click(taskList());
    await waitFor(() => expect(activeProbe().textContent).toBe(task));
    second.unmount();

    // The next load starts the entry over again.
    renderAt('/');
    fireEvent.click(screen.getByRole('button', { name: '代码漏洞审计工作区' }));
    await waitFor(() => expect(activeProbe().textContent).toBe(audit.route));
    expect(taskList()).toHaveAttribute('href', tasks);
  });

  it('keeps a code audit entry at its own page after a reload when the browser cannot store tabs', async () => {
    openTabsHook.real = true;
    const audit = codeAuditWorkspace();
    useWebUIContractPages.mockReturnValue({ pages: [], loading: false, error: null, refetch: vi.fn(), workspaces: [audit] });
    const list = `${audit.route}/audit-home`;
    const tasks = `${list}?view=audits`;
    const task = `${tasks}&scan_id=s2&mode=report`;
    // Readable, but full: the earlier load's task stays stored and every new write fails.
    localStorage.setItem('flocks_layout_open_tabs', JSON.stringify([{ href: '/', path: '/' }, { href: tasks, path: task }]));
    // jsdom's Storage keeps its methods on the prototype; the setup's fallback mock is a plain object.
    const methods = Object.prototype.hasOwnProperty.call(window.localStorage, 'setItem') ? window.localStorage : Storage.prototype;
    const setItem = methods.setItem;
    const full = vi.spyOn(methods, 'setItem').mockImplementation(function (this: Storage, key: string, value: string) {
      if (key === 'flocks_layout_open_tabs') throw new DOMException('quota', 'QuotaExceededError');
      setItem.call(this, key, value);
    });
    try {
      renderAt('/');
      fireEvent.click(screen.getByRole('button', { name: '代码漏洞审计工作区' }));
      await waitFor(() => expect(activeProbe().textContent).toBe(audit.route));
      // Opening the project list adds a tab record, which the browser refuses to store.
      fireEvent.click(screen.getByRole('link', { name: 'codeAuditProjects' }));
      await waitFor(() => expect(activeProbe().textContent).toBe(list));
      expect(full).toHaveBeenCalledWith('flocks_layout_open_tabs', expect.any(String));
      expect(screen.getByRole('link', { name: '任务列表' })).toHaveAttribute('href', tasks);
      fireEvent.click(screen.getByRole('link', { name: '任务列表' }));
      await waitFor(() => expect(activeProbe().textContent).toBe(tasks));
    } finally {
      full.mockRestore();
    }
  });

  it('takes the entry on screen back to its own page from a page inside it', async () => {
    renderAt('/workflows/w1');
    const workflows = screen.getByRole('link', { name: 'workflows' });
    expect(workflows).toHaveAttribute('aria-current', 'page');
    expect(workflows).toHaveAttribute('href', '/workflows');
    fireEvent.click(workflows);
    await waitFor(() => expect(activeProbe().textContent).toBe('/workflows'));
  });

  it.each(['disabled', 'locked', 'uninstalled'])('keeps the SOC page memory when an old link opens a %s audit suite', async (state) => {
    const socPage = '/contracts/webui/workspaces/soc_ui/soc_ui-overview?severity=high';
    localStorage.setItem('flocks_layout_workspace_paths', JSON.stringify({ 'scene:soc_ui': socPage }));
    const audit = sceneWorkspace('code_audit_ui', '代码漏洞审计工作区', {
      enabled: state !== 'disabled', locked: state === 'locked',
    });
    useWebUIContractPages.mockReturnValue({
      pages: [], loading: false, error: null, refetch: vi.fn(),
      workspaces: state === 'uninstalled' ? [sceneWorkspace('soc_ui', 'SOC 工作区')] : [sceneWorkspace('soc_ui', 'SOC 工作区'), audit],
    });
    renderAt('/contracts/webui/workspaces/code_audit_ui/code_audit_ui-overview?view=audits');
    await waitFor(() => expect(activeProbe().textContent).toBe('/scenes/suites'));
    fireEvent.click(screen.getByRole('button', { name: 'SOC 工作区' }));
    await waitFor(() => expect(activeProbe().textContent).toBe(socPage));
  });

  it('sends a scene workspace waiting for its configuration check to its scene, saying why', async () => {
    // Not pinned (no tab of its own): the route is scene management's, the path names the scene.
    const audit = sceneWorkspace('code_audit_ui', '代码漏洞审计工作区', { locked: true, lockReason: 'unconfigured', navPlacement: 'soc' });
    useWebUIContractPages.mockReturnValue({
      pages: [], loading: false, error: null, refetch: vi.fn(),
      workspaces: [sceneWorkspace('soc_ui', 'SOC 工作区'), audit],
    });
    renderAt('/contracts/webui/workspaces/code_audit_ui/code_audit_ui-overview');
    await waitFor(() => expect(activeProbe().textContent).toBe('/scenes/suites?workspace=code_audit_ui&reason=unconfigured'));
  });

  it('does not remember which scene the scene manager had open, for whoever signs in next', async () => {
    openTabsHook.real = true;
    renderAt('/scenes/suites?scene=private-of-a&tab=detail&detail=overview');
    await waitFor(() => expect(activeProbe().textContent).toBe('/scenes/suites?scene=private-of-a&tab=detail&detail=overview'));
    fireEvent.click(screen.getByRole('button', { name: 'workbench' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/'));
    expect(localStorage.getItem('flocks_layout_workspace_paths') ?? '').not.toContain('private-of-a');
    expect(localStorage.getItem('flocks_layout_open_tabs') ?? '').not.toContain('private-of-a');
    fireEvent.click(screen.getByRole('button', { name: 'sceneManagement' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/scenes/suites'));
    expect(screen.getByRole('button', { name: 'sceneManagement' })).toHaveAttribute('aria-current', 'page');
  });

  it('keeps the scene management sidebar, not the module it came from, while SOC is disabled', async () => {
    const audit = sceneWorkspace('code_audit_ui', '代码漏洞审计工作区');
    const soc = sceneWorkspace('soc_ui', 'SOC 工作区');
    const nav = { pages: [], loading: false, error: null, refetch: vi.fn(), workspaces: [soc, audit] };
    useWebUIContractPages.mockReturnValue(nav);
    const path = `${audit.route}/code_audit_ui-overview`;
    const view = renderAt(path);
    await waitFor(() => expect(activeProbe().textContent).toBe(path));
    fireEvent.click(screen.getByRole('button', { name: 'sceneManagement' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/scenes/suites'));
    nav.workspaces = [{ ...soc, enabled: false }, audit];
    view.rerender(
      <MemoryRouter initialEntries={[path]}>
        <Routes><Route path="/*" element={<Layout contentRoutes={routes} />} /></Routes>
      </MemoryRouter>,
    );
    const sidebar = screen.getByRole('navigation', { name: 'moduleNavigation' });
    await waitFor(() => expect(screen.getByRole('button', { name: 'sceneManagement' })).toHaveAttribute('aria-current', 'page'));
    expect(within(sidebar).queryByRole('link', { name: '代码漏洞审计工作区 概览' })).not.toBeInTheDocument();
    expect(within(sidebar).queryByRole('link', { name: 'newChat' })).not.toBeInTheDocument();
    expect(document.querySelector('aside')!.parentElement!.style.getPropertyValue('--sidebar-width')).toBe('64px');
  });

  it('hides the history panel outside the Agent workspace', async () => {
    useWebUIContractPages.mockReturnValue({
      pages: [], workspaces: [sceneWorkspace('soc_ui', 'SOC 工作区')], loading: false, error: null, refetch: vi.fn(),
    });
    renderAt('/contracts/webui/workspaces/soc_ui/soc_ui-overview');
    await waitFor(() => expect(screen.queryByTestId('history-panel')).not.toBeInTheDocument());
  });

  it('puts channels in the workshop and selects the right module for direct links', async () => {
    renderAt('/channels');
    expect(screen.getByRole('button', { name: 'agentWorkshop' })).toHaveAttribute('aria-current', 'page');
    expect(screen.getByRole('link', { name: 'channels' })).toHaveAttribute('aria-current', 'page');
    expect(screen.queryByTestId('history-panel')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'workbench' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/'));
    expect(screen.queryByRole('link', { name: 'channels' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'agentWorkshop' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/channels'));
  });

  it('opens settings from the footer menu with the settings sections in the sidebar', async () => {
    renderAt('/');
    fireEvent.click(screen.getByRole('button', { name: 'accountAndGlobal:admin' }));
    fireEvent.click(screen.getByRole('menuitem', { name: 'systemConfiguration' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/settings/preferences'));
    const sidebar = screen.getByRole('navigation', { name: 'moduleNavigation' });
    // A stock build has no edition sections; those an extension registers sort in by order.
    expect(within(sidebar).getAllByRole('link').map((link) => link.textContent)).toEqual([
      'settingsPreferences', 'accountManagement', 'systemLog', 'archivedData',
    ]);
    expect(screen.queryByTestId('history-panel')).not.toBeInTheDocument();
    fireEvent.click(within(sidebar).getByRole('link', { name: 'archivedData' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/settings/archived-data'));
    expect(within(sidebar).getByRole('link', { name: 'archivedData' })).toHaveAttribute('aria-current', 'page');
    expect(within(sidebar).queryByRole('link', { name: 'sceneSuiteManager' })).not.toBeInTheDocument();
    fireEvent.click(within(sidebar).getByRole('link', { name: 'settingsPreferences' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/settings/preferences'));
  });

  it('preserves settings permissions for members', () => {
    useAuth.mockReturnValue({ user: { username: 'member', role: 'member' }, logout: vi.fn() });
    renderAt('/settings/preferences');
    const sidebar = screen.getByRole('navigation', { name: 'moduleNavigation' });
    expect(within(sidebar).getAllByRole('link').map((link) => link.textContent)).toEqual([
      'settingsPreferences', 'accountManagement', 'systemLog', 'archivedData',
    ]);
  });

  it('combines account and version information in a single sidebar footer menu', () => {
    renderAt('/');
    const header = document.querySelector('[data-workspace-header]') as HTMLElement;
    const sidebar = document.querySelector('aside') as HTMLElement;
    expect(within(header).queryByText('admin')).not.toBeInTheDocument();
    expect(within(sidebar).getByText('admin')).toBeInTheDocument();
    expect(within(sidebar).queryByRole('button', { name: 'versionInfo' })).not.toBeInTheDocument();
    fireEvent.click(within(sidebar).getByRole('button', { name: 'accountAndGlobal:admin' }));
    const menu = screen.getByRole('menu', { name: 'accountAndGlobal:admin' });
    expect(within(menu).getByRole('menuitem', { name: 'checkUpdate' })).toBeInTheDocument();
    // The open build registers no extension entries: no upgrade link and no tag.
    expect(within(menu).queryByRole('menuitem', { name: /upgrade/i })).not.toBeInTheDocument();
    expect(menu.querySelector('.border')).toBeNull();
    for (const link of Array.from(menu.querySelectorAll('a'))) {
      expect(['/settings/preferences', 'https://portal.agentflocks.com']).toContain(link.getAttribute('href'));
    }
    expect(within(menu).getByRole('menuitem', { name: 'logout' })).toBeInTheDocument();
    expect(within(menu).queryByRole('menuitem', { name: 'channels' })).not.toBeInTheDocument();
  });

  it('switches language and persists all theme modes from header shortcuts', () => {
    render(<ThemeProvider><MemoryRouter><Layout contentRoutes={routes} /></MemoryRouter></ThemeProvider>);
    fireEvent.click(screen.getByRole('button', { name: 'language' }));
    expect(screen.getByRole('menuitemradio', { name: '简体中文' })).toHaveAttribute('aria-checked', 'true');
    fireEvent.click(screen.getByRole('menuitemradio', { name: 'English' }));
    expect(changeLanguage).toHaveBeenCalledWith('en-US');
    for (const mode of ['dark', 'light', 'system']) {
      fireEvent.click(screen.getByRole('button', { name: 'theme' }));
      fireEvent.click(screen.getByRole('menuitemradio', { name: `${mode}Theme` }));
      expect(localStorage.getItem('flocks_theme_mode')).toBe(mode);
      fireEvent.click(screen.getByRole('button', { name: 'theme' }));
      expect(screen.getByRole('menuitemradio', { name: `${mode}Theme` })).toHaveAttribute('aria-checked', 'true');
      fireEvent.keyDown(document, { key: 'Escape' });
    }
  });

  it('moves capability navigation into the workshop and remembers both modules', async () => {
    renderAt('/tasks');
    expect(screen.getByRole('button', { name: 'workbench' })).toHaveAttribute('aria-current', 'page');
    expect(screen.getByRole('link', { name: 'workspace' })).toHaveAttribute('href', '/workspace?tab=files');
    expect(screen.queryByRole('link', { name: 'workflows' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'agentWorkshop' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/agents'));
    expect(screen.queryByTestId('history-panel')).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /^tasks/ })).not.toBeInTheDocument();
    for (const name of ['capabilityOrchestration', 'knowledgeAndMemory', 'toolsAndModels']) {
      expect(screen.getByRole('heading', { name })).toBeInTheDocument();
    }
    fireEvent.click(screen.getByRole('link', { name: 'memory' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/workspace?tab=memory'));
    expect(screen.getByRole('link', { name: 'memory' })).toHaveAttribute('aria-current', 'page');
    fireEvent.click(screen.getByRole('button', { name: 'workbench' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/tasks'));
    fireEvent.click(screen.getByRole('button', { name: 'agentWorkshop' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/workspace?tab=memory'));
  });

  it.each(['knowledge', 'memory'])('opens a direct %s link in the workshop', (tab) => {
    renderAt(`/workspace?tab=${tab}`);
    expect(screen.getByRole('button', { name: 'agentWorkshop' })).toHaveAttribute('aria-current', 'page');
    expect(screen.getByRole('link', { name: tab === 'knowledge' ? 'knowledgeBase' : 'memory' })).toHaveAttribute('aria-current', 'page');
  });

  it('returns from settings when the remembered module is selected', async () => {
    localStorage.setItem('flocks_layout_current_workspace', 'agent-workshop');
    localStorage.setItem('flocks_layout_workspace_paths', JSON.stringify({ 'agent-workshop': '/tools' }));
    renderAt('/settings/preferences');
    const module = screen.getByRole('button', { name: 'agentWorkshop' });
    expect(module).not.toHaveAttribute('aria-current');
    fireEvent.click(module);
    await waitFor(() => expect(activeProbe().textContent).toBe('/tools'));
  });

  it('ignores old workbench paths that now belong to the workshop', async () => {
    localStorage.setItem('flocks_layout_workspace_paths', JSON.stringify({ agent: '/workflows/old' }));
    renderAt('/agents');
    fireEvent.click(screen.getByRole('button', { name: 'workbench' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/'));
  });

  it('confirms before logging out', async () => {
    const logout = vi.fn();
    useAuth.mockReturnValue({ user: { id: 'u1', username: 'admin', role: 'admin' }, logout });
    renderAt('/');
    fireEvent.click(screen.getByRole('button', { name: 'accountAndGlobal:admin' }));
    fireEvent.click(within(screen.getByRole('menu', { name: 'accountAndGlobal:admin' })).getByRole('menuitem', { name: 'logout' }));
    await waitFor(() => expect(confirmMock).toHaveBeenCalled());
    await waitFor(() => expect(logout).toHaveBeenCalled());
  });

  it('shows the update reminder for admins and opens the update dialog on check', async () => {
    checkUpdate.mockResolvedValue({ has_update: true, current_version: '2026.9.1', latest_version: '2026.9.2' });
    renderAt('/');
    await waitFor(() => expect(screen.getByText('newVersion')).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: 'accountAndGlobal:admin' }));
    fireEvent.click(within(screen.getByRole('menu', { name: 'accountAndGlobal:admin' })).getByRole('menuitem', { name: 'checkUpdate' }));
    await waitFor(() => expect(screen.getByRole('dialog', { name: 'update-modal' })).toBeInTheDocument());
  });

  it('asks the default update channel and forces a fresh check when opened by hand', async () => {
    renderAt('/');
    // A stock build leaves the channel unset, so the server picks its default.
    await waitFor(() => expect(checkUpdate).toHaveBeenCalledWith('zh-CN', undefined));
    fireEvent.click(screen.getByRole('button', { name: 'accountAndGlobal:admin' }));
    fireEvent.click(within(screen.getByRole('menu', { name: 'accountAndGlobal:admin' })).getByRole('menuitem', { name: 'checkUpdate' }));
    await waitFor(() => expect(screen.getByRole('dialog', { name: 'update-modal' })).toBeInTheDocument());
    expect(updateModalProps.at(-1)).toEqual(expect.objectContaining({ forceInitialCheck: true }));
    expect(updateModalProps.at(-1)).not.toHaveProperty('channel');
  });

  describe('on a machine with an enterprise licence', () => {
    const licensed = { available: true, previous: { license_id: 'lic-1', version: '2026.10.19' }, install_root: '/home/me/flockspro', can_start: true };
    const offered = { has_update: true, current_version: '2026.10.30', latest_version: '2026.11.04.31', channel: 'enterprise' };

    it('asks about the new enterprise edition before the first-run guide, which comes back after', async () => {
      enterpriseSituation.mockResolvedValue({ ...licensed, previous: { license_id: 'ubuntu-nn', version: '2026.10.19' } });
      enterpriseVersionInfo.mockResolvedValue(offered);
      onboardingAPI.getStatus.mockResolvedValue({ data: { completed: false } });
      renderAt('/');

      await waitFor(() => expect(screen.getByRole('dialog', { name: 'update-modal' })).toBeInTheDocument());
      expect(screen.queryByRole('dialog', { name: 'onboarding' })).not.toBeInTheDocument();

      act(() => { (updateModalProps.at(-1)?.onClose as () => void)(); });
      expect(await screen.findByRole('dialog', { name: 'onboarding' })).toBeInTheDocument();
      expect(screen.queryByRole('dialog', { name: 'update-modal' })).not.toBeInTheDocument();
    });

    it('holds the first-run guide back while Console is being asked, so nothing typed into it is lost', async () => {
      enterpriseSituation.mockResolvedValue(licensed);
      let answer: (info: unknown) => void = () => {};
      enterpriseVersionInfo.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
      onboardingAPI.getStatus.mockResolvedValue({ data: { completed: false } });
      renderAt('/');

      await waitFor(() => expect(enterpriseVersionInfo).toHaveBeenCalled());
      expect(onboardingAPI.getStatus).toHaveBeenCalled();
      expect(screen.queryByRole('dialog', { name: 'onboarding' })).not.toBeInTheDocument();

      await act(async () => { answer({ has_update: false, current_version: '2026.10.30', latest_version: null, error: 'Console 没有给' }); });
      expect(await screen.findByRole('dialog', { name: 'onboarding' })).toBeInTheDocument();
    });

    it('leaves the first-run guide on screen when something is found later: the dialog waits for it', async () => {
      enterpriseSituation.mockResolvedValue(licensed);
      enterpriseVersionInfo.mockResolvedValue({ has_update: false, current_version: '2026.10.30', latest_version: null, error: null });
      onboardingAPI.getStatus.mockResolvedValue({ data: { completed: false } });
      renderAt('/');
      expect(await screen.findByRole('dialog', { name: 'onboarding' })).toBeInTheDocument();

      enterpriseVersionInfo.mockResolvedValue(offered);
      fireEvent.click(screen.getByRole('button', { name: 'accountAndGlobal:admin' }));
      fireEvent.click(within(screen.getByRole('menu', { name: 'accountAndGlobal:admin' })).getByRole('menuitem', { name: 'checkUpdate' }));
      await waitFor(() => expect(enterpriseSituation).toHaveBeenCalledTimes(2));
      expect(screen.getByRole('dialog', { name: 'onboarding' })).toBeInTheDocument();
      expect(screen.queryByRole('dialog', { name: 'update-modal' })).not.toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: 'close-onboarding' }));
      expect(await screen.findByRole('dialog', { name: 'update-modal' })).toBeInTheDocument();
    });

    it('keeps the first-run guide when Console has nothing to offer', async () => {
      enterpriseSituation.mockResolvedValue(licensed);
      enterpriseVersionInfo.mockResolvedValue({ has_update: false, current_version: '2026.10.30', latest_version: null, error: '要先登录' });
      onboardingAPI.getStatus.mockResolvedValue({ data: { completed: false } });
      renderAt('/');

      expect(await screen.findByRole('dialog', { name: 'onboarding' })).toBeInTheDocument();
      await waitFor(() => expect(enterpriseVersionInfo).toHaveBeenCalled());
      expect(screen.getByRole('dialog', { name: 'onboarding' })).toBeInTheDocument();
      expect(screen.queryByRole('dialog', { name: 'update-modal' })).not.toBeInTheDocument();
    });

    it('reminds of the new enterprise edition, from Console, and its dialog upgrades to it', async () => {
      enterpriseSituation.mockResolvedValue(licensed);
      enterpriseVersionInfo.mockResolvedValue(offered);
      renderAt('/');
      await waitFor(() => expect(screen.getByText('newVersion')).toBeInTheDocument());
      await waitFor(() => expect(screen.getByRole('dialog', { name: 'update-modal' })).toBeInTheDocument());
      expect(updateModalProps.at(-1)).toEqual(expect.objectContaining({
        enterprise: { installRoot: '/home/me/flockspro', canStart: true },
        initialInfo: offered,
      }));
      // Not this project's releases: `flocks update` is for those.
      expect(checkUpdate).not.toHaveBeenCalled();
    });

    it('opens the same dialog on a check by hand, a Console that will not say being shown there', async () => {
      enterpriseSituation.mockResolvedValue(licensed);
      enterpriseVersionInfo.mockResolvedValue({ has_update: false, current_version: '2026.10.30', latest_version: null, error: '要先登录' });
      renderAt('/');
      await waitFor(() => expect(enterpriseVersionInfo).toHaveBeenCalled());
      // Nothing to offer: no reminder, no dialog of its own accord, and no release check instead.
      expect(screen.queryByText('newVersion')).not.toBeInTheDocument();
      expect(screen.queryByRole('dialog', { name: 'update-modal' })).not.toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: 'accountAndGlobal:admin' }));
      fireEvent.click(within(screen.getByRole('menu', { name: 'accountAndGlobal:admin' })).getByRole('menuitem', { name: 'checkUpdate' }));
      await waitFor(() => expect(screen.getByRole('dialog', { name: 'update-modal' })).toBeInTheDocument());
      expect(updateModalProps.at(-1)).toEqual(expect.objectContaining({ forceInitialCheck: true, enterprise: expect.any(Object) }));
      expect(checkUpdate).not.toHaveBeenCalled();
    });

    it('holds to what it knew when the machine cannot be asked just now', async () => {
      enterpriseSituation.mockResolvedValueOnce(licensed).mockRejectedValue(new Error('502'));
      enterpriseVersionInfo.mockResolvedValue(offered);
      renderAt('/');
      await waitFor(() => expect(screen.getByRole('dialog', { name: 'update-modal' })).toBeInTheDocument());
      fireEvent.click(screen.getByRole('button', { name: 'accountAndGlobal:admin' }));
      fireEvent.click(within(screen.getByRole('menu', { name: 'accountAndGlobal:admin' })).getByRole('menuitem', { name: 'checkUpdate' }));
      await waitFor(() => expect(enterpriseSituation).toHaveBeenCalledTimes(2));
      await waitFor(() => expect(updateModalProps.at(-1)).toEqual(expect.objectContaining({ forceInitialCheck: true })));
      expect(updateModalProps.at(-1)).toEqual(expect.objectContaining({ enterprise: { installRoot: '/home/me/flockspro', canStart: true } }));
    });

    it('knows the older backend by its own 404 for the question', async () => {
      enterpriseSituation.mockRejectedValue({ response: { status: 404, data: { error: 'HTTPException', message: 'Not Found' } } });
      renderAt('/');
      await waitFor(() => expect(noteOlderBackend).toHaveBeenCalledTimes(1));
    });

    it('does not take a proxy answering 404 for a service that is restarting for the older backend', async () => {
      // nginx's own page, as a gateway set up that way sends it for a service it cannot reach: not this service's JSON.
      const proxyPage = '<html>\r\n<head><title>404 Not Found</title></head>\r\n<body>\r\n<center><h1>404 Not Found</h1></center>\r\n<hr><center>nginx</center>\r\n</body>\r\n</html>\r\n';
      enterpriseSituation.mockRejectedValue({ response: { status: 404, data: proxyPage } });
      renderAt('/');
      await waitFor(() => expect(enterpriseSituation).toHaveBeenCalled());
      await waitFor(() => expect(checkUpdate).toHaveBeenCalled());
      expect(noteOlderBackend).not.toHaveBeenCalled();
    });

    it('finds out again on a check by hand: a licence taken since counts', async () => {
      enterpriseSituation.mockResolvedValueOnce({ available: true, previous: null, install_root: '/x', can_start: true });
      renderAt('/');
      await waitFor(() => expect(checkUpdate).toHaveBeenCalledWith('zh-CN', undefined));
      enterpriseSituation.mockResolvedValue(licensed);
      fireEvent.click(screen.getByRole('button', { name: 'accountAndGlobal:admin' }));
      fireEvent.click(within(screen.getByRole('menu', { name: 'accountAndGlobal:admin' })).getByRole('menuitem', { name: 'checkUpdate' }));
      await waitFor(() => expect(screen.getByRole('dialog', { name: 'update-modal' })).toBeInTheDocument());
      expect(updateModalProps.at(-1)).toEqual(expect.objectContaining({ enterprise: { installRoot: '/home/me/flockspro', canStart: true } }));
    });

    it('checks this project\'s releases when the licence has lapsed: the reminder and a check by hand alike', async () => {
      enterpriseSituation.mockResolvedValue({ ...licensed, previous: { license_id: 'lic-expired', version: '2026.10.19', license_status: 'expired', lapsed: true } });
      checkUpdate.mockResolvedValue({ has_update: true, current_version: 'v2026.11.09', latest_version: 'v2026.12.08' });
      renderAt('/');
      await waitFor(() => expect(screen.getByRole('dialog', { name: 'update-modal' })).toBeInTheDocument());
      expect(checkUpdate).toHaveBeenCalledWith('zh-CN', undefined);
      expect(updateModalProps.at(-1)).toEqual(expect.objectContaining({ enterprise: null }));
      fireEvent.click(screen.getByRole('button', { name: 'accountAndGlobal:admin' }));
      fireEvent.click(within(screen.getByRole('menu', { name: 'accountAndGlobal:admin' })).getByRole('menuitem', { name: 'checkUpdate' }));
      await waitFor(() => expect(enterpriseSituation).toHaveBeenCalledTimes(2));
      await waitFor(() => expect(updateModalProps.at(-1)).toEqual(expect.objectContaining({ forceInitialCheck: true })));
      expect(updateModalProps.at(-1)).toEqual(expect.objectContaining({ enterprise: null }));
      expect(enterpriseVersionInfo).not.toHaveBeenCalled();
    });

    it('a reminder still open when the licence lapses is asked again of this project\'s releases', async () => {
      enterpriseSituation.mockResolvedValue(licensed);
      enterpriseVersionInfo.mockResolvedValue(offered);
      const now = Date.now();
      const clock = vi.spyOn(Date, 'now').mockReturnValue(now);
      try {
        renderAt('/');
        await waitFor(() => expect(updateModalProps.at(-1)).toEqual(expect.objectContaining({ enterprise: expect.any(Object), initialInfo: offered })));
        enterpriseSituation.mockResolvedValue({ ...licensed, previous: { ...licensed.previous, license_status: 'expired', lapsed: true } });
        checkUpdate.mockResolvedValue({ has_update: true, current_version: 'v2026.11.09', latest_version: 'v2026.12.08' });
        const mounted = updateModalMounts.length;
        clock.mockReturnValue(now + 3_600_000);
        act(() => { window.dispatchEvent(new Event('focus')); });
        await waitFor(() => expect(checkUpdate).toHaveBeenCalled());
        // The dialog showing Console's offer gives way to a new one, which starts from the open
        // edition's answer or, before it has one, checks for itself.
        await waitFor(() => expect(updateModalMounts.length).toBe(mounted + 1));
        expect(updateModalMounts.at(-1)?.enterprise).toBeNull();
        expect(updateModalMounts.at(-1)?.initialInfo).not.toEqual(offered);
        await waitFor(() => expect(updateModalProps.at(-1)).toEqual(expect.objectContaining({
          enterprise: null,
          initialInfo: expect.objectContaining({ latest_version: 'v2026.12.08' }),
        })));
      } finally {
        clock.mockRestore();
      }
    });

    it('hands the dialog the question of the licence, for the checks it makes itself', async () => {
      enterpriseSituation.mockResolvedValue(licensed);
      enterpriseVersionInfo.mockResolvedValue(offered);
      renderAt('/');
      await waitFor(() => expect(screen.getByRole('dialog', { name: 'update-modal' })).toBeInTheDocument());
      const { resolveEnterprise } = updateModalProps.at(-1) as { resolveEnterprise: () => Promise<unknown> };
      enterpriseSituation.mockResolvedValue({ ...licensed, previous: { ...licensed.previous, lapsed: true } });
      await expect(resolveEnterprise()).resolves.toBeNull();
    });

    it('stays with this project\'s releases without a licence, with a lapsed one, or where the page cannot be asked', async () => {
      for (const situation of [
        () => Promise.resolve({ available: true, previous: { license_id: null, version: '2026.10.19' }, install_root: '/x', can_start: true }),
        () => Promise.resolve({ available: true, previous: { license_id: 'lic-1', version: '2026.10.19', lapsed: true }, install_root: '/x', can_start: true }),
        () => Promise.resolve({ available: false, previous: { license_id: 'lic-1' }, install_root: '/x', can_start: false }),
        () => Promise.reject(new Error('404')),
      ]) {
        vi.clearAllMocks();
        checkUpdate.mockResolvedValue({ has_update: false, current_version: '2026.9.1' });
        enterpriseSituation.mockImplementation(situation);
        const { unmount } = renderAt('/');
        await waitFor(() => expect(checkUpdate).toHaveBeenCalledWith('zh-CN', undefined));
        expect(enterpriseVersionInfo).not.toHaveBeenCalled();
        unmount();
      }
    });
  });

  const bundleRelease = (component: string, notes: string) => ({
    channel: 'bundle',
    current_version: 'v2026.10.16',
    latest_version: 'v2026.10.16',
    current_bundle_version: 'v2026.10.16',
    current_core_version: 'v2026.10.15',
    current_component_version: component,
    has_update: false,
    release_notes: notes,
    release_url: null,
    error: null,
  });

  it('announces an installed bundle with its own release notes, under the name the install shows', async () => {
    Object.assign(productNameContextValue, { productName: 'Acme Suite', configuredDisplayName: null, logoUrl: '/favicon.svg' });
    getCurrentRelease.mockResolvedValue(bundleRelease('2026.10.16', '报告中心不再列出空报告'));
    getNotificationAckStatus.mockResolvedValue({ acknowledged: false });
    renderAt('/');
    await waitFor(() => expect(notificationModal).toHaveBeenCalled());
    const id = 'whats-new-bundle-v2026.10.16-core-v2026.10.15-component-v2026.10.16';
    expect(getNotificationAckStatus).toHaveBeenCalledWith(id);
    expect(notificationModal.mock.lastCall?.[0].notifications).toEqual([
      expect.objectContaining({
        id,
        kind: 'whats_new',
        title: 'Acme Suite v2026.10.16.0 更新内容',
        body: '报告中心不再列出空报告',
        version: 'v2026.10.16',
      }),
    ]);
  });

  it('announces a release an update channel installed, which has no separate core or component version', async () => {
    Object.assign(productNameContextValue, { productName: 'Acme Suite', configuredDisplayName: null, logoUrl: '/favicon.svg' });
    getCurrentRelease.mockResolvedValue({
      ...bundleRelease('2026.11.5', '这一版的发布说明'),
      channel: 'acme',
      current_version: '2026.11.5',
      latest_version: null,
      current_bundle_version: '2026.11.5',
      current_core_version: null,
      current_component_version: null,
    });
    getNotificationAckStatus.mockResolvedValue({ acknowledged: false });
    renderAt('/');
    await waitFor(() => expect(notificationModal).toHaveBeenCalled());
    expect(getNotificationAckStatus).toHaveBeenCalledWith('whats-new-acme-v2026.11.5');
    expect(notificationModal.mock.lastCall?.[0].notifications).toEqual([
      expect.objectContaining({ title: 'Acme Suite v2026.11.05.0 更新内容', body: '这一版的发布说明', version: 'v2026.11.5' }),
    ]);
  });

  it('reads a bundle version an installer recorded under its edition prefix', async () => {
    Object.assign(productNameContextValue, { productName: 'Acme Suite', configuredDisplayName: null, logoUrl: '/favicon.svg' });
    getCurrentRelease.mockResolvedValue({ ...bundleRelease('acme-v2026.10.16', '说明'), current_bundle_version: 'acme-v2026.10.16' });
    getNotificationAckStatus.mockResolvedValue({ acknowledged: false });
    renderAt('/');
    await waitFor(() => expect(notificationModal).toHaveBeenCalled());
    expect(getNotificationAckStatus).toHaveBeenCalledWith('whats-new-bundle-v2026.10.16-core-v2026.10.15-component-v2026.10.16');
    expect(notificationModal.mock.lastCall?.[0].notifications).toEqual([
      expect.objectContaining({ title: 'Acme Suite v2026.10.16.0 更新内容', version: 'v2026.10.16' }),
    ]);
  });

  it('does not let a dismissed bundle component hide a same-number component update', async () => {
    Object.assign(productNameContextValue, { productName: 'Acme Suite', configuredDisplayName: null, logoUrl: '/favicon.svg' });
    getCurrentRelease.mockResolvedValue(bundleRelease('2026.10.16', '组件 2026.10.16 的说明'));
    getNotificationAckStatus.mockResolvedValue({ acknowledged: false });
    const first = renderAt('/');
    await waitFor(() => expect(getNotificationAckStatus).toHaveBeenCalled());
    const dismissedId = getNotificationAckStatus.mock.calls[0][0];
    first.unmount();
    vi.clearAllMocks();

    getCurrentRelease.mockResolvedValue(bundleRelease('2026.10.17', '组件 2026.10.17 的说明'));
    getNotificationAckStatus.mockImplementation(async (id: string) => ({ acknowledged: id === dismissedId }));
    renderAt('/');
    await waitFor(() => expect(notificationModal).toHaveBeenCalled());
    expect(getNotificationAckStatus).not.toHaveBeenCalledWith(dismissedId);
    expect(notificationModal.mock.lastCall?.[0].notifications).toEqual([
      expect.objectContaining({ body: '组件 2026.10.17 的说明', title: 'Acme Suite v2026.10.16.0 更新内容' }),
    ]);
  });

  it('keeps the Core release notice for a Core install', async () => {
    getCurrentRelease.mockResolvedValue({
      // The server names its own releases' channel.
      channel: 'flocks',
      current_version: '2026.10.15',
      latest_version: '2026.10.15',
      has_update: false,
      release_notes: 'OSS 2026.10.15 notes',
      release_url: null,
      error: null,
    });
    getNotificationAckStatus.mockResolvedValue({ acknowledged: false });
    renderAt('/');
    await waitFor(() => expect(notificationModal).toHaveBeenCalled());
    expect(getNotificationAckStatus).toHaveBeenCalledWith('whats-new-2026.10.15');
    expect(notificationModal.mock.lastCall?.[0].notifications).toEqual([
      expect.objectContaining({
        id: 'whats-new-2026.10.15',
        title: 'Flocks v2026.10.15.0 更新内容',
        body: 'OSS 2026.10.15 notes',
      }),
    ]);
  });

  it('surfaces active tasks and backend notifications in the bell menu', async () => {
    getActiveNotifications.mockResolvedValue([{ id: 'n1', kind: 'announcement', title: '系统公告', summary: '内容', highlights: [], priority: 10 }]);
    const { container } = renderAt('/');
    await waitFor(() => expect(container.querySelector('[data-notification-dot]')).not.toBeNull());
    fireEvent.click(screen.getByRole('button', { name: 'notifications' }));
    const menu = screen.getByRole('menu', { name: 'notifications' });
    expect(within(menu).getByText('tasksInProgress:3')).toBeInTheDocument();
    await waitFor(() => expect(within(menu).getByText('系统公告')).toBeInTheDocument());
  });

  it('starts a new chat from the Agent sidebar', async () => {
    renderAt('/');
    fireEvent.click(screen.getByRole('button', { name: 'newChat' }));
    await waitFor(() => expect(activeProbe().textContent).toBe('/sessions'));
  });
});

describe('Layout onboarding', () => {
  it('opens onboarding for an admin when the first-run setup is not complete', async () => {
    onboardingAPI.getStatus.mockResolvedValue({ data: { completed: false } });
    renderAt('/');
    expect(await screen.findByRole('dialog', { name: 'onboarding' })).toBeInTheDocument();
  });

  it('does not automatically reopen dismissed onboarding, including after a fresh mount', async () => {
    onboardingAPI.getStatus.mockResolvedValue({ data: { completed: false, dismissed: true } });
    const firstView = renderAt('/');
    await waitFor(() => expect(onboardingAPI.getStatus).toHaveBeenCalledOnce());
    expect(screen.queryByRole('dialog', { name: 'onboarding' })).not.toBeInTheDocument();
    firstView.unmount();

    renderAt('/');
    await waitFor(() => expect(onboardingAPI.getStatus).toHaveBeenCalledTimes(2));
    expect(screen.queryByRole('dialog', { name: 'onboarding' })).not.toBeInTheDocument();
  });

  it('lets admins manually reopen dismissed onboarding', async () => {
    onboardingAPI.getStatus.mockResolvedValue({ data: { completed: false, dismissed: true } });
    renderAt('/');
    await waitFor(() => expect(onboardingAPI.getStatus).toHaveBeenCalledOnce());
    expect(screen.queryByRole('dialog', { name: 'onboarding' })).not.toBeInTheDocument();

    await act(async () => {
      window.dispatchEvent(new Event('flocks:open-onboarding'));
    });
    expect(await screen.findByRole('dialog', { name: 'onboarding' })).toBeInTheDocument();
  });

  it('does not bypass a dismissal when the status request fails, while manual opening still works', async () => {
    onboardingAPI.getStatus.mockRejectedValue(new Error('temporary network failure'));
    renderAt('/');
    await act(async () => {});
    expect(onboardingAPI.getStatus).toHaveBeenCalledOnce();
    expect(screen.queryByRole('dialog', { name: 'onboarding' })).not.toBeInTheDocument();

    await act(async () => { window.dispatchEvent(new Event('flocks:open-onboarding')); });
    expect(await screen.findByRole('dialog', { name: 'onboarding' })).toBeInTheDocument();
  });

  it('does not reopen a manually closed guide when an earlier automatic status response arrives', async () => {
    let resolveStatus!: (value: { data: { completed: boolean } }) => void;
    onboardingAPI.getStatus.mockReturnValue(new Promise((resolve) => { resolveStatus = resolve; }));
    renderAt('/');
    await waitFor(() => expect(onboardingAPI.getStatus).toHaveBeenCalledOnce());
    await act(async () => { window.dispatchEvent(new Event('flocks:open-onboarding')); });
    expect(await screen.findByRole('dialog', { name: 'onboarding' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'close-onboarding' }));
    expect(screen.queryByRole('dialog', { name: 'onboarding' })).not.toBeInTheDocument();

    await act(async () => { resolveStatus({ data: { completed: false } }); });
    expect(screen.queryByRole('dialog', { name: 'onboarding' })).not.toBeInTheDocument();
  });

  it('keeps onboarding away from members: no status check, no prompt, no event opener', async () => {
    useAuth.mockReturnValue({ user: { id: 'u2', username: 'member', role: 'member' }, logout: vi.fn() });
    onboardingAPI.getStatus.mockResolvedValue({ data: { completed: false } });
    renderAt('/');
    await act(async () => {
      window.dispatchEvent(new Event('flocks:open-onboarding'));
    });
    expect(onboardingAPI.getStatus).not.toHaveBeenCalled();
    expect(screen.queryByRole('dialog', { name: 'onboarding' })).not.toBeInTheDocument();
  });

  it('closes onboarding when the signed-in user is no longer an admin', async () => {
    onboardingAPI.getStatus.mockResolvedValue({ data: { completed: false } });
    const { rerender } = renderAt('/');
    expect(await screen.findByRole('dialog', { name: 'onboarding' })).toBeInTheDocument();

    useAuth.mockReturnValue({ user: { id: 'u2', username: 'member', role: 'member' }, logout: vi.fn() });
    rerender(
      <MemoryRouter initialEntries={['/']}>
        <Routes><Route path="/*" element={<Layout contentRoutes={routes} />} /></Routes>
      </MemoryRouter>,
    );
    expect(screen.queryByRole('dialog', { name: 'onboarding' })).not.toBeInTheDocument();
  });
});

describe('Layout content panes', () => {
  // Settings sections scroll with the page; the system log viewer sizes its own
  // card from the viewport and scrolls inside it, so it needs no special pane.
  it.each(['/settings/system-logs', '/settings/account'])('wraps %s in the scrolling min-h-full wrapper', async (path) => {
    renderAt(path);

    const text = path.endsWith('system-logs') ? 'system logs page' : 'account page';
    const wrapper = (await screen.findByText(text)).parentElement as HTMLElement;
    expect(wrapper.className).toContain('min-h-full');
    expect(wrapper.className).not.toContain('min-h-0');
    expect(wrapper.parentElement?.className).toContain('overflow-y-auto');
  });
});
