import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import HubPage from './index';
import type { HubCatalogEntry } from '@/api/hub';

// The hub with the plugin rules on: access column, sort, selection, install scope.
const { hubAPI, accessAPI, state, startUse } = vi.hoisted(() => ({
  startUse: vi.fn(),
  hubAPI: {
    catalog: vi.fn(),
    catalogPage: vi.fn(),
    categories: vi.fn(),
    refresh: vi.fn(),
    install: vi.fn(),
    installStream: vi.fn(),
    update: vi.fn(),
    previewUpdate: vi.fn(),
    uninstall: vi.fn(),
    get: vi.fn(),
    files: vi.fn(),
    fileContent: vi.fn(),
  },
  accessAPI: {
    groups: vi.fn(),
    setGrants: vi.fn(),
  },
  state: {
    role: 'admin',
    status: { enabled: true, isAdmin: true, pending: 0 } as { enabled: boolean; isAdmin: boolean; pending: number },
  },
}));

vi.mock('@/api/hub', () => ({ hubAPI }));
vi.mock('@/api/pluginAccess', () => ({ pluginAccessAPI: accessAPI }));
vi.mock('@/hooks/usePluginAccessStatus', () => ({
  usePluginAccessStatus: () => state.status,
  notifyPluginAccessChanged: vi.fn(),
}));
vi.mock('@/hooks/useDebouncedValue', () => ({ useDebouncedValue: <T,>(value: T) => value }));
vi.mock('@/contexts/ProductNameContext', () => ({ useProductName: () => ({ productName: 'Flocks' }) }));
vi.mock('@/contexts/AuthContext', () => ({ useAuth: () => ({ user: { id: 'u-1', role: state.role } }) }));
vi.mock('@/components/common/Toast', () => ({ useToast: () => ({ error: vi.fn(), success: vi.fn() }) }));
vi.mock('@/components/common/LoadingSpinner', () => ({ default: () => <div>loading</div> }));
vi.mock('react-i18next', () => ({
  // A count shows after the key (更多筛选（已选 N）, 清空（N）): the counts can be checked.
  useTranslation: () => ({
    i18n: { language: 'en-US' },
    t: (key: string, options?: { count?: number }) => (options?.count === undefined ? key : `${key} ${options.count}`),
    ready: true,
  }),
}));
// The drawer and dialogs have their own specs; here only what the page hands them.
vi.mock('@/components/pluginAccess/PluginDrawer', () => ({
  default: (props: { target: { type: string; id: string; name: string }; initialTab?: string }) => (
    <div data-testid="stub-drawer" data-tab={props.initialTab}>{`${props.target.type}:${props.target.id}:${props.target.name}`}</div>
  ),
}));
vi.mock('@/components/pluginAccess/startUse', () => ({ startPluginUse: startUse }));
vi.mock('@/components/pluginAccess/RequestUseDialog', () => ({
  default: (props: { id: string }) => <div data-testid="stub-request">{props.id}</div>,
}));
vi.mock('@/components/pluginAccess/BatchAccessDialog', () => ({
  default: (props: { plugins: Array<{ id: string }>; action?: string }) => (
    <div data-testid="stub-batch" data-action={props.action}>{props.plugins.map((p) => p.id).join(',')}</div>
  ),
}));
vi.mock('@/components/pluginAccess/InstallScopeDialog', () => ({
  default: (props: { onConfirm: (choice: unknown) => void; onCancel: () => void }) => (
    <div>
      <button type="button" onClick={() => props.onConfirm({ access: 'groups', groups: ['g1'] })}>stub-confirm-scope</button>
      <button type="button" onClick={props.onCancel}>stub-cancel-scope</button>
    </div>
  ),
}));

const facets = { type: {}, category: {}, tags: {}, useCases: {}, state: {}, trust: {}, riskLevel: {} };

function entry(id: string, name: string, extra: Partial<HubCatalogEntry> = {}): HubCatalogEntry {
  return {
    id,
    type: 'tool',
    name,
    description: `${name} description`,
    version: '1.0.0',
    category: 'security',
    tags: [],
    useCases: [],
    domains: [],
    capabilities: [],
    trust: 'verified',
    riskLevel: 'low',
    state: 'installed',
    source: 'bundled',
    manifestPath: `${id}/manifest.json`,
    native: false,
    ...extra,
  } as HubCatalogEntry;
}

function page(items: HubCatalogEntry[]) {
  return { data: { items, total: items.length, offset: 0, limit: 25, facets } };
}

function renderHub() {
  return render(<MemoryRouter><HubPage /></MemoryRouter>);
}

const managed = entry('alpha', 'Alpha', {
  access: {
    level: 'edit', ownership: 'official', isOwner: false, canManage: true, canEdit: true, hasCode: false,
    scope: [{ kind: 'group', id: 'g1', label: 'Analysts', level: 'use' }], runtimeId: 'alpha-runtime',
  },
});
const visibleOnly = entry('beta', 'Beta', {
  access: { level: 'view', ownership: 'official', isOwner: false, canManage: false, canEdit: false, hasCode: false },
});

function row(name: string) {
  return screen.getByText(name, { selector: 'button' }).closest('tr') as HTMLElement;
}

describe('HubPage with plugin access rules', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    state.role = 'admin';
    state.status = { enabled: true, isAdmin: true, pending: 0 };
    hubAPI.categories.mockResolvedValue({ data: { categories: [], tags: [], useCases: [] } });
    hubAPI.catalog.mockResolvedValue({ data: [] });
    hubAPI.previewUpdate.mockResolvedValue({ data: { scope: 'global', token: 't', requiresConfirmation: false, items: [] } });
    hubAPI.install.mockResolvedValue({ data: {} });
    accessAPI.groups.mockResolvedValue({ data: [{ id: 'g1', name: 'Analysts', description: '', members: [], memberNames: {}, disabled: false, pluginCount: 1 }] });
    accessAPI.setGrants.mockResolvedValue({ data: { status: 'applied', request: null } });
    startUse.mockResolvedValue('/sessions/s1');
  });

  it('shows an admin who each row is opened to; 授权 opens the drawer on 访问授权 by the runtime id', async () => {
    hubAPI.catalogPage.mockResolvedValue(page([managed, visibleOnly]));
    renderHub();

    expect(await screen.findByText('Alpha')).toBeInTheDocument();
    expect(hubAPI.catalogPage).toHaveBeenCalledWith(expect.objectContaining({ includeLocal: true }));
    expect(screen.getByRole('columnheader', { name: /hub.scopeColumn/ })).toBeInTheDocument();
    expect(within(row('Alpha')).getByText('Analysts')).toBeInTheDocument();
    expect(within(row('Alpha')).getByText('ownership.official')).toBeInTheDocument();

    await userEvent.click(within(row('Alpha')).getByRole('button', { name: /actions.grant/ }));
    // The rules are keyed by the runtime id, not the hub id.
    expect(screen.getByTestId('stub-drawer')).toHaveTextContent('tool:alpha-runtime:Alpha');
    expect(screen.getByTestId('stub-drawer')).toHaveAttribute('data-tab', 'access');
  });

  it('opens the drawer on its overview from the plugin name', async () => {
    hubAPI.catalogPage.mockResolvedValue(page([managed]));
    renderHub();
    await userEvent.click(await screen.findByRole('button', { name: 'Alpha' }));
    expect(screen.getByTestId('stub-drawer')).toHaveTextContent('tool:alpha-runtime:Alpha');
    expect(screen.getByTestId('stub-drawer')).not.toHaveAttribute('data-tab');
  });

  it('gives an admin only 授权 on a colleague\'s shared plugin: no request, no uninstall', async () => {
    const shared = entry('gamma', 'Gamma', {
      type: 'skill', source: 'local',
      access: { level: 'view', ownership: 'personal', ownerName: 'Bo', isOwner: false, canManage: false, canEdit: false, hasCode: true },
    });
    hubAPI.catalogPage.mockResolvedValue(page([managed, shared]));
    renderHub();

    expect(await screen.findByText('Gamma')).toBeInTheDocument();
    expect(within(row('Gamma')).getByText('ownership.personal · Bo')).toBeInTheDocument();
    expect(within(row('Gamma')).getByRole('button', { name: /actions.grant/ })).toBeInTheDocument();
    expect(within(row('Gamma')).queryByRole('button', { name: 'actions.request' })).not.toBeInTheDocument();
    // Nor removed from here: it is the owner's.
    expect(within(row('Alpha')).getByRole('button', { name: /Uninstall/ })).toBeInTheDocument();
    expect(within(row('Gamma')).queryByRole('button', { name: /Uninstall/ })).not.toBeInTheDocument();
  });

  it('gives an admin 授权 but no uninstall on a plugin made before the rules, which nobody owns', async () => {
    const legacy = entry('old-notes', 'Old notes', {
      type: 'skill', source: 'local', version: '',
      access: { level: 'edit', ownership: 'official', isOwner: false, canManage: true, canEdit: true, hasCode: false, scope: [] },
    });
    hubAPI.catalogPage.mockResolvedValue(page([managed, legacy]));
    renderHub();

    expect(await screen.findByText('Old notes')).toBeInTheDocument();
    expect(within(row('Old notes')).getByRole('button', { name: /actions.grant/ })).toBeInTheDocument();
    // Its own page manages it: the hub's uninstall would delete what a user made.
    expect(within(row('Alpha')).getByRole('button', { name: /Uninstall/ })).toBeInTheDocument();
    expect(within(row('Old notes')).queryByRole('button', { name: /Uninstall/ })).not.toBeInTheDocument();
  });

  it('counts the rows at each level in the 权限 filter row', async () => {
    hubAPI.catalogPage.mockResolvedValue({
      data: { items: [managed, visibleOnly], total: 2, offset: 0, limit: 25, facets: { ...facets, access: { view: 1, edit: 1 } } },
    });
    renderHub();
    await screen.findByText('Alpha');

    expect(screen.getByRole('button', { name: 'Can see 1' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Can use 0' })).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Can edit 1' }));
    await waitFor(() => expect(hubAPI.catalogPage).toHaveBeenLastCalledWith(expect.objectContaining({ access: 'edit' })));
    expect(screen.getByRole('button', { name: 'Can edit 1' })).toHaveClass('text-red-600');
  });

  it('shows 授权对象 beside 权限 and 状态, folds 归属, type, use case and tag under 更多筛选 and counts what is picked there', async () => {
    hubAPI.catalogPage.mockResolvedValue({
      data: {
        items: [managed], total: 1, offset: 0, limit: 25,
        facets: { ...facets, ownership: { official: 1, personal: 2 }, subjects: { all: 3, 'group:g1': 1, none: 4 } },
      },
    });
    renderHub();
    await screen.findByText('Alpha');

    // 授权对象 is one of the permission rows: shown without opening 更多筛选.
    expect(screen.getByTestId('folded-filter-count')).toHaveTextContent('hub.moreFilters');
    expect(screen.queryByRole('button', { name: /hub.official/ })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'roles.short.all 3' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'roles.member 0' })).toBeInTheDocument();
    expect(await screen.findByRole('button', { name: 'Analysts 1' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'hub.notOpened 4' })).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Analysts 1' }));
    await waitFor(() => expect(hubAPI.catalogPage).toHaveBeenLastCalledWith(expect.objectContaining({ subject: 'group:g1' })));
    // Picked in sight: not counted as folded, but cleared with the rest.
    expect(screen.getByTestId('folded-filter-count')).toHaveTextContent(/^hub\.moreFilters$/);
    expect(screen.getByRole('button', { name: 'hub.clear 1' })).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: /hub.moreFilters/ }));
    expect(screen.getByTestId('folded-filter-count')).toHaveTextContent('hub.lessFilters');
    expect(screen.getByRole('button', { name: 'hub.personal 2' })).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'hub.personal 2' }));
    await waitFor(() => expect(hubAPI.catalogPage).toHaveBeenLastCalledWith(expect.objectContaining({ ownership: 'personal', subject: 'group:g1' })));
    await userEvent.click(screen.getByRole('button', { name: /hub.lessFilters/ }));
    // Only 归属 counts as picked under 更多筛选; 清空 counts both.
    expect(screen.getByTestId('folded-filter-count')).toHaveTextContent(/^hub\.moreFiltersPicked 1$/);
    expect(screen.getByRole('button', { name: 'hub.clear 2' })).toBeInTheDocument();
    // The rows in sight, top to bottom: 权限, 状态, 授权对象; the folded ones are gone.
    expect(screen.queryByRole('button', { name: 'hub.personal 2' })).not.toBeInTheDocument();
    // The first of each in the page is the filter card's row label (the table below has a Status column too).
    const rows = ['Access', 'Status', 'Granted to'].map((label) => screen.getAllByText(label, { exact: true })[0]);
    expect(rows[0].compareDocumentPosition(rows[1]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(rows[1].compareDocumentPosition(rows[2]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    await userEvent.click(screen.getByRole('button', { name: 'hub.clear 2' }));
    await waitFor(() => expect(hubAPI.catalogPage).toHaveBeenLastCalledWith(expect.objectContaining({ ownership: undefined, subject: undefined })));
    expect(screen.getByTestId('folded-filter-count')).toHaveTextContent('hub.moreFilters');
  });

  it('cycles the sort of the status column: ascending, descending, default', async () => {
    hubAPI.catalogPage.mockResolvedValue(page([managed]));
    renderHub();
    await screen.findByText('Alpha');

    await userEvent.click(screen.getByTestId('hub-sort-state'));
    await waitFor(() => expect(hubAPI.catalogPage).toHaveBeenLastCalledWith(expect.objectContaining({ sort: 'state', order: 'asc' })));
    expect(screen.getByTestId('hub-sort-state')).toHaveClass('text-red-600');
    await userEvent.click(screen.getByTestId('hub-sort-state'));
    await waitFor(() => expect(hubAPI.catalogPage).toHaveBeenLastCalledWith(expect.objectContaining({ sort: 'state', order: 'desc' })));
    await userEvent.click(screen.getByTestId('hub-sort-state'));
    await waitFor(() => expect(hubAPI.catalogPage).toHaveBeenLastCalledWith(expect.objectContaining({ sort: undefined, order: undefined })));
    expect(screen.getByTestId('hub-sort-state')).not.toHaveClass('text-red-600');
  });

  it('selects the page and opens the batch access dialog with the runtime ids', async () => {
    hubAPI.catalogPage.mockResolvedValue(page([managed, visibleOnly]));
    renderHub();
    await screen.findByText('Alpha');

    await userEvent.click(screen.getByTestId('hub-select-page'));
    const bar = screen.getByTestId('hub-batch-bar');
    expect(bar).toHaveTextContent('2 selected');
    await userEvent.click(within(bar).getByRole('button', { name: /Change access/ }));
    expect(screen.getByTestId('stub-batch')).toHaveTextContent('alpha-runtime,beta');
    expect(screen.getByTestId('stub-batch')).toHaveAttribute('data-action', 'open');
  });

  it('counts what each batch step would touch and starts 撤销 on revoke', async () => {
    hubAPI.catalogPage.mockResolvedValue(page([managed, visibleOnly]));
    renderHub();
    await screen.findByText('Alpha');

    await userEvent.click(screen.getByTestId('hub-select-page'));
    const bar = screen.getByTestId('hub-batch-bar');
    // Only Alpha is managed and installed; Beta is only visible to this admin.
    expect(within(bar).getByRole('button', { name: 'Uninstall (1)' })).toBeEnabled();
    expect(within(bar).getByRole('button', { name: 'Install' })).toBeDisabled();
    expect(within(bar).getByRole('button', { name: 'Install' })).toHaveAttribute('title', 'None of the selected official plugins can be installed or completed');
    expect(within(bar).getByRole('button', { name: 'Update' })).toBeDisabled();
    await userEvent.click(within(bar).getByRole('button', { name: 'Revoke' }));
    expect(screen.getByTestId('stub-batch')).toHaveAttribute('data-action', 'revoke');
  });

  it('shows the version, whose plugin it is, and the owner\'s 共享 and 去使用', async () => {
    const mine = entry('notes', 'Notes', {
      type: 'skill', source: 'local', version: '', installedVersion: '2.1.0',
      access: {
        level: 'edit', ownership: 'personal', ownerName: 'Bo', isOwner: true, canManage: true, canEdit: true, hasCode: false,
        scope: [], runtimeId: 'notes-rt',
      },
    });
    hubAPI.catalogPage.mockResolvedValue(page([managed, mine]));
    renderHub();
    await screen.findByText('Notes');
    expect(within(row('Alpha')).getByText('v1.0.0')).toBeInTheDocument();
    expect(within(row('Notes')).getByText('v2.1.0')).toBeInTheDocument();
    expect(within(row('Notes')).getByText('ownership.personal · ownership.mine')).toBeInTheDocument();
    expect(within(row('Notes')).getByText('scope.notOpened')).toBeInTheDocument();

    await userEvent.click(within(row('Notes')).getByRole('button', { name: /actions.use/ }));
    await waitFor(() => expect(startUse).toHaveBeenCalledWith({ type: 'skill', id: 'notes-rt', name: 'Notes' }, expect.any(Function), expect.any(Function)));
    await userEvent.click(within(row('Notes')).getByRole('button', { name: /actions.share/ }));
    expect(screen.getByTestId('stub-drawer')).toHaveTextContent('skill:notes-rt:Notes');
    expect(screen.getByTestId('stub-drawer')).toHaveAttribute('data-tab', 'access');
  });

  it('shows no version for a personal plugin found on disk', async () => {
    const draft = entry('draft', 'Draft', {
      source: 'local', version: '0.0.0',
      access: { level: 'edit', ownership: 'personal', ownerName: 'Bo', isOwner: true, canManage: true, canEdit: true, hasCode: false, scope: [] },
    });
    hubAPI.catalogPage.mockResolvedValue(page([draft]));
    renderHub();
    await screen.findByText('Draft');
    expect(within(row('Draft')).queryByText('v0.0.0')).not.toBeInTheDocument();
    expect(within(row('Draft')).getByText('-')).toBeInTheDocument();
  });

  it('asks who may use a plugin before installing it and sends the choice', async () => {
    hubAPI.catalogPage.mockResolvedValue(page([entry('gamma', 'Gamma', {
      state: 'available',
      access: { level: 'edit', ownership: 'official', isOwner: false, canManage: true, canEdit: true, hasCode: false, scope: [] },
    })]));
    renderHub();
    await screen.findByText('Gamma');

    // Not installed yet: nothing to go and use.
    expect(within(row('Gamma')).queryByRole('button', { name: /actions.use/ })).not.toBeInTheDocument();
    await userEvent.click(within(row('Gamma')).getByRole('button', { name: 'Install' }));
    expect(hubAPI.install).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole('button', { name: 'stub-confirm-scope' }));
    await waitFor(() => expect(hubAPI.install).toHaveBeenCalledWith('tool', 'gamma', 'global', { access: 'groups', groups: ['g1'] }));
  });

  it('installs nothing when the scope question is cancelled', async () => {
    hubAPI.catalogPage.mockResolvedValue(page([entry('gamma', 'Gamma', { state: 'available' })]));
    renderHub();
    await screen.findByText('Gamma');

    await userEvent.click(within(row('Gamma')).getByRole('button', { name: 'Install' }));
    await userEvent.click(screen.getByRole('button', { name: 'stub-cancel-scope' }));
    expect(hubAPI.previewUpdate).not.toHaveBeenCalled();
    expect(hubAPI.install).not.toHaveBeenCalled();
  });

  it('lets a member ask for a plugin they can only see, without selection or 授权对象 filters', async () => {
    state.role = 'member';
    state.status = { enabled: true, isAdmin: false, pending: 0 };
    hubAPI.catalogPage.mockResolvedValue(page([visibleOnly]));
    renderHub();
    await screen.findByText('Beta');

    expect(screen.queryByTestId('hub-select-page')).not.toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: /hub.myAccess/ })).toBeInTheDocument();
    expect(hubAPI.catalogPage).toHaveBeenCalledWith(expect.objectContaining({ subject: undefined }));
    expect(accessAPI.groups).not.toHaveBeenCalled();
    // Nor 授权, nor the hub's install buttons.
    expect(within(row('Beta')).queryByRole('button', { name: /actions.grant/ })).not.toBeInTheDocument();
    expect(within(row('Beta')).queryByRole('button', { name: /Uninstall/ })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /hub.moreFilters/ }));
    expect(screen.getByRole('button', { name: /hub.official/ })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /hub.notOpened/ })).not.toBeInTheDocument();

    await userEvent.click(within(row('Beta')).getByRole('button', { name: 'actions.request' }));
    expect(screen.getByTestId('stub-request')).toHaveTextContent('beta');
  });

  it('shows a member 已申请 while their request waits, and 去使用 once they may use it', async () => {
    state.role = 'member';
    state.status = { enabled: true, isAdmin: false, pending: 0 };
    const asked = entry('asked', 'Asked', {
      access: { level: 'view', ownership: 'official', isOwner: false, canManage: false, canEdit: false, hasCode: false, requested: true },
    });
    const usable = entry('usable', 'Usable', {
      access: { level: 'use', ownership: 'official', isOwner: false, canManage: false, canEdit: false, hasCode: false, runtimeId: 'usable-rt' },
    });
    hubAPI.catalogPage.mockResolvedValue(page([asked, usable]));
    renderHub();
    await screen.findByText('Usable');

    expect(within(row('Asked')).getByRole('button', { name: 'actions.requested' })).toBeDisabled();
    await userEvent.click(within(row('Usable')).getByRole('button', { name: /actions.use/ }));
    await waitFor(() => expect(startUse).toHaveBeenCalledWith({ type: 'tool', id: 'usable-rt', name: 'Usable' }, expect.any(Function), expect.any(Function)));
  });

  it('pages under the table the prototype\'s way', async () => {
    hubAPI.catalogPage.mockResolvedValue({ data: { items: [managed], total: 60, offset: 0, limit: 25, facets } });
    renderHub();
    await screen.findByText('Alpha');
    expect(screen.getByText('hub.showing')).toBeInTheDocument();
    expect(screen.getByText('1 / 3')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Next' }));
    await waitFor(() => expect(hubAPI.catalogPage).toHaveBeenLastCalledWith(expect.objectContaining({ offset: 25 })));
  });

  it('keeps the plain table while the rules are off', async () => {
    state.status = { enabled: false, isAdmin: true, pending: 0 };
    hubAPI.catalogPage.mockResolvedValue(page([entry('delta', 'Delta')]));
    renderHub();
    await screen.findByText('Delta');

    expect(hubAPI.catalogPage).toHaveBeenCalledWith(expect.not.objectContaining({ includeLocal: true }));
    expect(screen.queryByTestId('hub-sort-state')).not.toBeInTheDocument();
    expect(screen.queryByTestId('hub-select-page')).not.toBeInTheDocument();
    expect(screen.queryByTestId('stub-drawer')).not.toBeInTheDocument();
  });
});
