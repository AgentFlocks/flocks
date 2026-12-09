import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { HubCatalogEntry } from '@/api/hub';
import type { PluginAccessView } from '@/api/pluginAccess';
import PluginDrawer, { type PluginDrawerTarget } from './PluginDrawer';

const { hub, api, toast, status, startUse, workflowGet } = vi.hoisted(() => ({
  hub: { catalog: vi.fn(), get: vi.fn(), files: vi.fn(), fileContent: vi.fn() },
  api: { plugin: vi.fn(), setGrants: vi.fn(), batch: vi.fn(), summaries: vi.fn() },
  toast: { success: vi.fn(), error: vi.fn() },
  status: { current: { enabled: true, isAdmin: true, pending: 0 } },
  startUse: vi.fn(),
  workflowGet: vi.fn(),
}));

vi.mock('@/api/hub', () => ({ hubAPI: hub }));
vi.mock('@/api/workflow', () => ({ workflowAPI: { get: workflowGet } }));
vi.mock('@/api/pluginAccess', () => ({ pluginAccessAPI: api }));
vi.mock('@/hooks/usePluginAccessStatus', () => ({
  usePluginAccessStatus: () => status.current,
  notifyPluginAccessChanged: vi.fn(),
}));
vi.mock('@/components/common/Toast', () => ({ useToast: () => toast }));
vi.mock('@/components/common/LoadingSpinner', () => ({ default: () => <div>loading</div> }));
vi.mock('@/pages/WorkflowDetail/FlowCanvas', () => ({
  default: (props: { nodeNotes?: Record<string, { tone: string; text: string }> }) => (
    <div data-testid="flow-canvas">
      {Object.entries(props.nodeNotes ?? {}).map(([id, note]) => <span key={id} data-note={id}>{`${note.tone}:${note.text}`}</span>)}
    </div>
  ),
}));
vi.mock('./startUse', () => ({ startPluginUse: startUse }));
vi.mock('./TransferModal', () => ({ default: () => <div data-testid="stub-transfer" /> }));
vi.mock('./RequestUseDialog', () => ({ default: (props: { id: string }) => <div data-testid="stub-request">{props.id}</div> }));
// The add modal has its own spec: here it hands back a group and a dependency to open with it.
vi.mock('./AddGrantModal', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./AddGrantModal')>()),
  default: (props: { existing: string[]; deps: Array<{ type: string; id: string }>; onSubmit: (result: unknown) => Promise<void> }) => (
    <button
      type="button"
      data-existing={props.existing.join(',')}
      data-deps={props.deps.map((dep) => `${dep.type}:${dep.id}`).join(',')}
      onClick={() => void props.onSubmit({ subject: { kind: 'group', id: 'g2' }, level: 'use', deps: [{ type: 'skill', id: 'helper' }] })}
    >
      stub-add
    </button>
  ),
}));
vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key: string, opts?: Record<string, unknown>) => (opts?.name ? `${key}:${String(opts.name)}` : key), ready: true }),
  Trans: ({ i18nKey }: { i18nKey: string }) => <>{i18nKey}</>,
}));

function view(extra: Partial<PluginAccessView> = {}): PluginAccessView {
  return {
    type: 'tool', id: 'scanner-rt', name: 'Scanner', enabled: true, hasCode: true, risk: 'medium',
    ownership: 'official', ownerId: null, ownerName: null, level: 'edit', source: '管理员', requested: false,
    canManage: true, canEdit: true, isOwner: false, hasRule: true, everyoneByDefault: false,
    grants: [
      { subject: { kind: 'all' }, level: 'view', label: '全员', inactive: false, members: 4 },
      { subject: { kind: 'group', id: 'g1' }, level: 'use', label: 'Analysts', inactive: false, members: 2 },
      { subject: { kind: 'user', id: 'u2' }, level: 'use', label: 'Bo', inactive: false, members: 1 },
    ],
    pending: [],
    ...extra,
  };
}

const hubEntry = {
  id: 'scanner', type: 'tool', name: 'Scanner', description: 'Scans', version: '1.2.0', installedVersion: '1.2.0',
  category: 'security', tags: ['web'], useCases: ['recon'], domains: [], capabilities: [], trust: 'verified', riskLevel: 'medium',
  state: 'installed', source: 'bundled', manifestPath: 'tools/scanner/manifest.json', native: false,
  access: { level: 'edit', ownership: 'official', isOwner: false, canManage: true, canEdit: true, hasCode: true, runtimeId: 'scanner-rt', shownLevel: 'use' },
} as unknown as HubCatalogEntry;

function renderDrawer(target: Partial<PluginDrawerTarget> = {}, props: { initialTab?: 'overview' | 'access' | 'files' } = {}) {
  const onClose = vi.fn();
  const onChanged = vi.fn();
  render(
    <MemoryRouter initialEntries={['/hub']}>
      <Routes>
        <Route path="/hub" element={(
          <PluginDrawer
            target={{ type: 'tool', id: 'scanner-rt', name: 'Scanner', entry: hubEntry, ...target }}
            initialTab={props.initialTab}
            onClose={onClose}
            onChanged={onChanged}
          />
        )}
        />
        <Route path="*" element={<div data-testid="navigated" />} />
      </Routes>
    </MemoryRouter>,
  );
  return { onClose, onChanged };
}

describe('PluginDrawer (the v0.5 prototype\'s plugin drawer)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    status.current = { enabled: true, isAdmin: true, pending: 0 };
    api.plugin.mockResolvedValue({ data: view() });
    api.setGrants.mockResolvedValue({ data: { status: 'applied', request: null } });
    api.batch.mockResolvedValue({ data: { changed: 1, skipped: [] } });
    api.summaries.mockResolvedValue({ data: { enabled: true, items: { helper: { level: 'view' } } } });
    hub.get.mockResolvedValue({ data: { dependencies: { skills: ['helper'], tools: [] }, permissions: { network: true, tools: ['bash'] } } });
    hub.catalog.mockResolvedValue({ data: [hubEntry] });
    startUse.mockResolvedValue('/sessions/s1');
  });

  it('lays out the official plugin\'s tabs and, on 概览, the admin\'s level as the hub files it', async () => {
    renderDrawer({}, { initialTab: 'overview' });
    const tabs = within(screen.getByRole('tablist')).getAllByRole('tab').map((tab) => tab.textContent);
    expect(tabs).toEqual(['drawer.tabs.overview', 'drawer.tabs.files', 'drawer.tabs.deps', 'drawer.tabs.access', 'drawer.tabs.versions']);
    expect(screen.getByRole('tab', { name: 'drawer.tabs.overview' })).toHaveClass('border-red-600');
    expect(screen.getByText('tools/scanner/manifest.json')).toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId('drawer-my-access')).toHaveTextContent('level.use（管理员）'));
    expect(await screen.findByText('drawer.perm.network')).toBeInTheDocument();
    expect(screen.getByText('drawer.perm.tool:bash')).toBeInTheDocument();
  });

  it('lists 访问授权 by role, group and colleague, and saves a level change as the whole list', async () => {
    const { onChanged } = renderDrawer({}, { initialTab: 'access' });
    const group = await screen.findByTestId('grant-row-group:g1');
    expect(screen.getByText('access.officialBanner')).toBeInTheDocument();
    expect(screen.getByText('access.sections.role')).toBeInTheDocument();
    expect(screen.getByText('access.sections.user')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /access.manageRoles/ })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'access.transfer' })).not.toBeInTheDocument();

    const level = within(group).getByRole('combobox');
    // Only admins hide; 可编辑 is for personal skills and agents.
    expect(within(level).getByRole('option', { name: 'level.denyExplicit' })).toBeEnabled();
    expect(within(level).getByRole('option', { name: 'access.editDisabled' })).toBeDisabled();
    await userEvent.selectOptions(level, 'deny');
    await waitFor(() => expect(api.setGrants).toHaveBeenCalledWith('tool', 'scanner-rt', [
      { subject: { kind: 'all' }, level: 'view' },
      { subject: { kind: 'group', id: 'g1' }, level: 'deny' },
      { subject: { kind: 'user', id: 'u2' }, level: 'use' },
    ]));
    expect(toast.success).toHaveBeenCalledWith('access.tierChanged');
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(api.plugin).toHaveBeenCalledTimes(2);

    await userEvent.click(within(screen.getByTestId('grant-row-user:u2')).getByRole('button', { name: 'access.revokeOf:Bo' }));
    await waitFor(() => expect(api.setGrants).toHaveBeenLastCalledWith('tool', 'scanner-rt', [
      { subject: { kind: 'all' }, level: 'view' },
      { subject: { kind: 'group', id: 'g1' }, level: 'use' },
    ]));
  });

  it('adds a grant and opens the dependencies it needs to the same subject', async () => {
    renderDrawer({}, { initialTab: 'access' });
    await screen.findByTestId('grant-row-group:g1');
    await userEvent.click(screen.getByRole('button', { name: /access.add/ }));
    expect(screen.getByRole('button', { name: 'stub-add' })).toHaveAttribute('data-existing', 'all:,group:g1,user:u2');
    await userEvent.click(screen.getByRole('button', { name: 'stub-add' }));
    await waitFor(() => expect(api.batch).toHaveBeenCalledWith([{ type: 'skill', id: 'helper' }], { kind: 'group', id: 'g2' }, 'use', 'raise'));
    expect(api.setGrants).toHaveBeenCalledWith('tool', 'scanner-rt', [
      { subject: { kind: 'all' }, level: 'view' },
      { subject: { kind: 'group', id: 'g1' }, level: 'use' },
      { subject: { kind: 'user', id: 'u2' }, level: 'use' },
      { subject: { kind: 'group', id: 'g2' }, level: 'use' },
    ]);
    await waitFor(() => expect(screen.queryByRole('button', { name: 'stub-add' })).not.toBeInTheDocument());
  });

  it('shows the everyone-may-use default as a 全员 row before any rule', async () => {
    api.plugin.mockResolvedValue({ data: view({ hasRule: false, everyoneByDefault: true, grants: [] }) });
    renderDrawer({}, { initialTab: 'access' });
    const row = await screen.findByTestId('grant-row-all:');
    expect(row).toHaveTextContent('roles.all');
    expect(row).toHaveTextContent('access.byDefault');
    expect(screen.getByText('access.configured')).toBeInTheDocument();
    // Taking it away leaves the plugin opened to nobody (a rule with no grants).
    await userEvent.click(within(row).getByRole('button', { name: 'access.revokeOf:roles.all' }));
    await waitFor(() => expect(api.setGrants).toHaveBeenCalledWith('tool', 'scanner-rt', []));
  });

  it('gives the owner of a personal skill 共享与所有权, transfer, and an approval wait for wide shares', async () => {
    status.current = { enabled: true, isAdmin: false, pending: 0 };
    api.plugin.mockResolvedValue({ data: view({
      type: 'skill', id: 'notes', name: 'Notes', hasCode: false, ownership: 'personal', ownerId: 'u2', ownerName: 'Bo', isOwner: true,
      grants: [{ subject: { kind: 'group', id: 'g1' }, level: 'use', label: 'Analysts', inactive: false, members: 2 }],
    }) });
    api.setGrants.mockResolvedValue({ data: { status: 'pending', request: { id: 'r1' } } });
    renderDrawer({ type: 'skill', id: 'notes', name: 'Notes', entry: null }, { initialTab: 'access' });

    const group = await screen.findByTestId('grant-row-group:g1');
    expect(screen.getByRole('tab', { name: 'drawer.tabs.share' })).toBeInTheDocument();
    expect(screen.getByText('access.ownerBanner')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /access.manageRoles/ })).not.toBeInTheDocument();
    const level = within(group).getByRole('combobox');
    expect(within(level).queryByRole('option', { name: 'level.denyExplicit' })).not.toBeInTheDocument();
    expect(within(level).getByRole('option', { name: 'level.edit' })).toBeEnabled();

    await userEvent.click(screen.getByRole('button', { name: 'access.transfer' }));
    expect(screen.getByTestId('stub-transfer')).toBeInTheDocument();
    await userEvent.selectOptions(level, 'edit');
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('access.submitted'));
  });

  it('holds the owner\'s share changes while one waits for an admin, and says to withdraw it first', async () => {
    // A second share would replace the waiting one on the server: the colleague added first would be dropped.
    status.current = { enabled: true, isAdmin: false, pending: 0 };
    api.plugin.mockResolvedValue({ data: view({
      type: 'skill', id: 'notes', name: 'Notes', hasCode: true, ownership: 'personal', ownerId: 'u2', ownerName: 'Bo', isOwner: true,
      grants: [{ subject: { kind: 'group', id: 'g1' }, level: 'use', label: 'Analysts', inactive: false, members: 2 }],
      pending: [{ kind: 'share', status: 'pending' } as never],
    }) });
    renderDrawer({ type: 'skill', id: 'notes', name: 'Notes', entry: null }, { initialTab: 'access' });
    const group = await screen.findByTestId('grant-row-group:g1');
    expect(screen.getByText('access.pendingShareLocked')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /access.add/ })).toBeDisabled();
    expect(within(group).getByRole('combobox')).toBeDisabled();
    expect(within(group).getByRole('button', { name: 'access.revokeOf:Analysts' })).toBeDisabled();
  });

  it('keeps an admin\'s denial out of what the owner saves, and shows it read only', async () => {
    status.current = { enabled: true, isAdmin: false, pending: 0 };
    api.plugin.mockResolvedValue({ data: view({
      type: 'skill', id: 'notes', name: 'Notes', hasCode: false, ownership: 'personal', ownerId: 'u2', ownerName: 'Bo', isOwner: true,
      grants: [
        { subject: { kind: 'user', id: 'u3' }, level: 'use', label: 'Al', inactive: false, members: 1 },
        { subject: { kind: 'user', id: 'u4' }, level: 'deny', label: 'Cy', inactive: false, members: 1 },
      ],
    }) });
    renderDrawer({ type: 'skill', id: 'notes', name: 'Notes', entry: null }, { initialTab: 'access' });
    const denied = await screen.findByTestId('grant-row-user:u4');
    expect(within(denied).getByRole('combobox')).toBeDisabled();
    expect(within(denied).queryByRole('button', { name: 'access.revokeOf:Cy' })).not.toBeInTheDocument();
    // The server keeps the admin's denial; sending it from a member is refused.
    await userEvent.click(within(screen.getByTestId('grant-row-user:u3')).getByRole('button', { name: 'access.revokeOf:Al' }));
    await waitFor(() => expect(api.setGrants).toHaveBeenCalledWith('skill', 'notes', []));
  });

  it('hands the add modal what a personal workflow\'s nodes call, for 一键补齐', async () => {
    workflowGet.mockResolvedValue({ data: { workflowJson: {
      start: 'a',
      nodes: [
        { id: 'a', type: 'tool', tool_name: 'case_tool' },
        { id: 'b', type: 'subworkflow', workflow_id: 'child' },
        { id: 'c', type: 'python', code: 'tool.run_safe("case_tool")' },
      ],
      edges: [],
    } } });
    api.plugin.mockResolvedValue({ data: view({
      type: 'workflow', id: 'mine', name: 'Mine', hasCode: true, ownership: 'personal', ownerId: 'admin-1', ownerName: 'admin', isOwner: true,
    }) });
    renderDrawer({ type: 'workflow', id: 'mine', name: 'Mine', entry: null }, { initialTab: 'access' });
    await screen.findByTestId('grant-row-group:g1');
    await userEvent.click(screen.getByRole('button', { name: /access.add/ }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'stub-add' })).toHaveAttribute('data-deps', 'tool:case_tool,workflow:child'));
    expect(workflowGet).toHaveBeenCalledWith('mine');
  });

  it('only shows a member who cannot manage it that it is read-only, and lets them ask for it', async () => {
    status.current = { enabled: true, isAdmin: false, pending: 0 };
    api.plugin.mockResolvedValue({ data: view({ level: 'view', canManage: false, canEdit: false, grants: undefined }) });
    renderDrawer({ entry: { ...hubEntry, access: { ...hubEntry.access!, level: 'view', shownLevel: undefined, canManage: false } } }, { initialTab: 'access' });
    expect(await screen.findByText('access.readOnly')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /access.add/ })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'actions.request' }));
    expect(screen.getByTestId('stub-request')).toHaveTextContent('scanner-rt');
  });

  it('finds the hub row when a capability page opens it, and opens 去使用', async () => {
    status.current = { enabled: true, isAdmin: false, pending: 0 };
    api.plugin.mockResolvedValue({ data: view({ level: 'use', canManage: false, grants: undefined }) });
    renderDrawer({ entry: undefined }, { initialTab: 'overview' });
    await waitFor(() => expect(hub.catalog).toHaveBeenCalledWith({ q: 'scanner-rt', type: 'tool', includeLocal: true }));
    expect(await screen.findByText('tools/scanner/manifest.json')).toBeInTheDocument();
    await userEvent.click(await screen.findByRole('button', { name: 'actions.use' }));
    await waitFor(() => expect(startUse).toHaveBeenCalledWith({ type: 'tool', id: 'scanner-rt', name: 'Scanner' }, expect.any(Function), expect.any(Function)));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('use.toast:Scanner'));
  });

  it('points a personal plugin\'s files to its own page and opens a hub plugin\'s main file', async () => {
    renderDrawer({ type: 'skill', id: 'notes', name: 'Notes', entry: null }, { initialTab: 'files' });
    expect(screen.getByText('drawer.localFiles')).toBeInTheDocument();
    expect(hub.files).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole('button', { name: /drawer.openLocal/ }));
    expect(screen.getByTestId('navigated')).toBeInTheDocument();
  });

  it('loads a hub skill\'s files on its tab and shows SKILL.md first', async () => {
    hub.files.mockResolvedValue({ data: { type: 'dir', name: '', path: '', children: [
      { type: 'file', name: 'a.py', path: 'a.py', previewable: true, children: [] },
      { type: 'file', name: 'SKILL.md', path: 'SKILL.md', previewable: true, children: [] },
    ] } });
    hub.fileContent.mockResolvedValue({ data: { path: 'SKILL.md', size: 12, content: '# Notes skill' } });
    renderDrawer({ type: 'skill', id: 'notes', name: 'Notes', entry: { ...hubEntry, id: 'notes', type: 'skill' } as HubCatalogEntry });
    // A skill opens on its files.
    expect(screen.getByRole('tab', { name: 'drawer.tabs.files' })).toHaveAttribute('aria-selected', 'true');
    expect(await screen.findByText('# Notes skill')).toBeInTheDocument();
    expect(hub.fileContent).toHaveBeenCalledWith('skill', 'notes', 'SKILL.md');
  });

  it('marks each node of a workflow with the viewer\'s access to what it calls, and nothing when that is unknown', async () => {
    const workflow = {
      start: 'intake',
      nodes: [
        { id: 'intake', type: 'python', code: 'outputs["n"] = 1' },
        { id: 'intel', type: 'tool', tool_name: 'ti_query' },
        { id: 'edr', type: 'python', code: 'r = tool.run_safe("edr_device", ip=ip)\nq = tool.run("ti_query")' },
        { id: 'pick', type: 'python', code: 'for name in NAMES:\n    tool.run_safe(name)' },
      ],
      edges: [],
    };
    hub.fileContent.mockResolvedValue({ data: { path: 'workflow.json', size: 1, content: JSON.stringify(workflow) } });
    api.summaries.mockResolvedValue({ data: { enabled: true, items: { ti_query: { level: 'use' }, edr_device: { level: 'view' } } } });
    const triage = { ...hubEntry, id: 'triage', type: 'workflow', access: { ...hubEntry.access, runtimeId: 'triage' } } as HubCatalogEntry;
    renderDrawer({ type: 'workflow', id: 'triage', name: 'Triage', entry: triage });

    const note = async (id: string) => (await screen.findByTestId('flow-canvas')).querySelector(`[data-note="${id}"]`);
    await waitFor(async () => expect(await note('intel')).toHaveTextContent('ok:drawer.flowNode.granted'));
    expect(hub.fileContent).toHaveBeenCalledWith('workflow', 'triage', 'workflow.json');
    expect(api.summaries).toHaveBeenCalledWith('tool', ['ti_query', 'edr_device']);
    expect(await note('intake')).toHaveTextContent('muted:drawer.flowNode.builtin');
    expect(await note('edr')).toHaveTextContent('warn:drawer.flowNode.missing');
    expect(await note('pick')).toHaveTextContent('muted:drawer.flowNode.dynamic');
  });

  it('leaves the flow unmarked when the access check fails', async () => {
    hub.fileContent.mockResolvedValue({ data: { path: 'workflow.json', size: 1, content: JSON.stringify({
      start: 'intel', nodes: [{ id: 'intel', type: 'tool', tool_name: 'ti_query' }], edges: [],
    }) } });
    api.summaries.mockRejectedValue(new Error('offline'));
    const triage = { ...hubEntry, id: 'triage', type: 'workflow', access: { ...hubEntry.access, runtimeId: 'triage' } } as HubCatalogEntry;
    renderDrawer({ type: 'workflow', id: 'triage', name: 'Triage', entry: triage });
    const canvas = await screen.findByTestId('flow-canvas');
    await waitFor(() => expect(api.summaries).toHaveBeenCalled());
    expect(canvas.querySelector('[data-note]')).toBeNull();
  });

  it('closes on Escape and on the overlay, not inside the panel', async () => {
    const { onClose } = renderDrawer({}, { initialTab: 'overview' });
    fireEvent.mouseDown(screen.getByTestId('plugin-drawer'));
    expect(onClose).not.toHaveBeenCalled();
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(onClose).toHaveBeenCalledTimes(1);
    fireEvent.mouseDown(screen.getByTestId('plugin-drawer').parentElement as HTMLElement);
    expect(onClose).toHaveBeenCalledTimes(2);
  });
});
