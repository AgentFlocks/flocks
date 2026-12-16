import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { __resetExtensionSlotCacheForTesting } from '@/components/extensions/ExtensionSlot';
import ConfigPage from './index';

const { registry, access } = vi.hoisted(() => ({
  registry: {
    routes: [] as unknown[],
    navItems: [] as unknown[],
    settingsSections: [] as unknown[],
    slots: [] as Array<{ id: string; slot: string; component: () => JSX.Element }>,
    i18n: {},
  },
  access: { current: { enabled: false, isAdmin: false, pending: 0 } as { enabled: boolean; isAdmin: boolean; pending: number } | null },
}));

vi.mock('@ext/registry', () => ({ default: registry }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock('@/pages/AdminUsers', () => ({ default: () => <div data-testid="admin-users">User management</div> }));
vi.mock('@/components/pluginAccess/GroupsPanel', () => ({ default: () => <div data-testid="groups-panel">Groups</div> }));
vi.mock('@/components/pluginAccess/AccessDefaults', () => ({ default: () => <div data-testid="access-defaults">Defaults</div> }));
vi.mock('@/hooks/usePluginAccessStatus', () => ({ usePluginAccessStatus: () => access.current }));

describe('ConfigPage', () => {
  beforeEach(() => {
    registry.slots = [];
    __resetExtensionSlotCacheForTesting();
    access.current = { enabled: false, isAdmin: false, pending: 0 };
  });

  it('shows user management directly without the duplicate logout action or inner tab', () => {
    render(<ConfigPage />);
    expect(screen.getByRole('heading', { name: 'admin.pageTitle' })).toBeInTheDocument();
    expect(screen.getByTestId('admin-users')).toBeInTheDocument();
    expect(screen.queryByRole('tab')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'actions.logout' })).not.toBeInTheDocument();
    expect(screen.queryByText('socketGateway')).not.toBeInTheDocument();
    expect(screen.queryByTestId('groups-panel')).not.toBeInTheDocument();
    expect(screen.queryByTestId('access-defaults')).not.toBeInTheDocument();
  });

  it('adds the user groups and the plugin defaults for an admin when the plugin rules are on', () => {
    access.current = { enabled: true, isAdmin: true, pending: 0 };
    render(<ConfigPage />);
    expect(screen.getByTestId('groups-panel')).toBeInTheDocument();
    expect(screen.getByTestId('access-defaults')).toBeInTheDocument();
  });

  it('keeps the user groups and the plugin defaults from a member', () => {
    access.current = { enabled: true, isAdmin: false, pending: 0 };
    render(<ConfigPage />);
    expect(screen.queryByTestId('groups-panel')).not.toBeInTheDocument();
    expect(screen.queryByTestId('access-defaults')).not.toBeInTheDocument();
  });

  it('gives the whole page to a private build that registers one, header included', () => {
    registry.slots = [{ id: 'pro-accounts', slot: 'settings.account', component: () => <h1>Directory</h1> }];
    render(<ConfigPage />);
    expect(screen.getByRole('heading', { name: 'Directory' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'admin.pageTitle' })).not.toBeInTheDocument();
    expect(screen.queryByTestId('admin-users')).not.toBeInTheDocument();
  });
});
