import type { ReactNode } from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { MemoryRouter } from 'react-router-dom';
import SkillPage from './index';
import zhSkill from '@/locales/zh-CN/skill.json';

const { statusMock, listMock, refreshMock, updateGroupMock, getMock, toggleMock, installDepsMock, toastErrorMock, toastSuccessMock, toastWarningMock, tMock } = vi.hoisted(() => ({
  toastWarningMock: vi.fn(),
  updateGroupMock: vi.fn(), getMock: vi.fn(), toggleMock: vi.fn(), installDepsMock: vi.fn(),
  statusMock: vi.fn(),
  listMock: vi.fn(),
  refreshMock: vi.fn(),
  toastErrorMock: vi.fn(),
  toastSuccessMock: vi.fn(),
  tMock: vi.fn((key: string) => key),
}));

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: tMock,
    ready: true,
  }),
}));

vi.mock('@/components/common/Toast', async (importOriginal) => ({
  // Keep the module's other exports (GroupNav uses useOptionalToast).
  ...(await importOriginal<typeof import('@/components/common/Toast')>()),
  useToast: () => ({
    error: toastErrorMock,
    success: toastSuccessMock,
    warning: toastWarningMock,
  }),
}));

vi.mock('@/api/skill', async () => {
  const actual = await vi.importActual<typeof import('@/api/skill')>('@/api/skill');
  return {
    ...actual,
    skillAPI: {
      ...actual.skillAPI,
      status: statusMock,
      list: listMock,
      refresh: refreshMock,
      get: getMock,
      updateGroup: updateGroupMock,
      toggle: toggleMock,
      installDeps: installDepsMock,
      delete: vi.fn(),
    },
  };
});

vi.mock('@/components/common/PageHeader', () => ({
  default: ({ title, description, action }: { title: string; description: string; action?: ReactNode }) => (
    <div>
      <h1>{title}</h1>
      <p>{description}</p>
      {action}
    </div>
  ),
}));

vi.mock('@/components/common/LoadingSpinner', () => ({
  default: () => <div>loading</div>,
}));

vi.mock('@/components/common/EmptyState', () => ({
  default: ({ title, description, action }: { title: string; description: string; action?: ReactNode }) => (
    <div>
      <div>{title}</div>
      <div>{description}</div>
      {action}
    </div>
  ),
}));

function makeSkill(name: string) {
  return {
    name,
    description: `${name} description`,
    location: `/tmp/${name}/SKILL.md`,
    source: 'user',
  };
}

function makeUiHiddenSkill(name: string) {
  return {
    ...makeSkill(name),
    ui_hidden: true,
  };
}

vi.mock('./SkillSheet', () => ({ default: () => <div data-testid="skill-sheet" /> }));

// The plugin rules: off unless a test turns them on (their summaries have tests of their own).
const access = vi.hoisted(() => ({ current: { enabled: false, isAdmin: true, pending: 0 } }));
const summariesMock = vi.hoisted(() => vi.fn(async () => ({ data: { enabled: true, items: {} } })));
vi.mock('@/hooks/usePluginAccessStatus', () => ({
  PLUGIN_ACCESS_CHANGED_EVENT: 'flocks:plugin-access-changed',
  notifyPluginAccessChanged: () => window.dispatchEvent(new Event('flocks:plugin-access-changed')),
  usePluginAccessStatus: () => access.current,
}));
vi.mock('@/api/pluginAccess', () => ({
  pluginAccessAPI: { summaries: summariesMock },
}));

describe('SkillPage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    access.current = { enabled: false, isAdmin: true, pending: 0 };
    const labels: Record<string, string> = { 'table.type': zhSkill.table.type, 'table.name': zhSkill.table.name,
      'table.source': zhSkill.table.source, 'table.enabled': zhSkill.table.enabled, 'table.actions': zhSkill.table.actions };
    tMock.mockImplementation((key: string) => labels[key] ?? key);
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    updateGroupMock.mockResolvedValue({ data: {} });
    refreshMock.mockResolvedValue({ data: {} });
  });

  it.each(['project', 'flocks'])('blocks builtin %s group writes and mixed-group operations, preserving the default table', async (source) => {
    let inventory = [
      { ...makeSkill('builtin'), source, group: 'Mixed', group_readonly: false },
      { ...makeSkill('custom'), group: 'Mixed' },
      { ...makeUiHiddenSkill('invisible'), group: 'Hidden' },
    ];
    statusMock.mockImplementation(async () => ({ data: inventory }));
    listMock.mockImplementation(async () => ({ data: inventory }));
    updateGroupMock.mockImplementation(async (name, group) => {
      inventory = inventory.map((skill) => skill.name === name ? { ...skill, group } : skill);
      return { data: {} };
    });
    render(<SkillPage />);
    await screen.findByText('builtin');
    expect(screen.getAllByRole('columnheader').map((cell) => cell.textContent)).toEqual(['类型', '名称', '来源', '启用', '操作']);
    expect(screen.queryByText('Hidden')).not.toBeInTheDocument();
    const builtin = screen.getByText('builtin').closest('tr')!;
    const custom = screen.getByText('custom').closest('tr')!;
    const dataTransfer = { setData: vi.fn() };
    expect(fireEvent.dragStart(builtin, { dataTransfer })).toBe(false);
    expect(dataTransfer.setData).not.toHaveBeenCalled();
    fireEvent.click(within(builtin).getByRole('button', { name: 'editGroup' }));
    expect(toastWarningMock).toHaveBeenCalledTimes(2);
    expect(toastWarningMock).toHaveBeenLastCalledWith('pluginGroups:readOnly.builtinSkill');
    expect(updateGroupMock).not.toHaveBeenCalled();
    expect(listMock).not.toHaveBeenCalled();
    expect(within(builtin).getByText('table.builtin')).toBeInTheDocument();
    expect(within(custom).getByText('table.custom')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'renameNamed' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'deleteNamed' })).toBeDisabled();
    fireEvent.keyDown(builtin, { key: 'm', altKey: true });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    fireEvent.click(within(custom).getByRole('button', { name: 'editGroup' }));
    expect(getMock).not.toHaveBeenCalled();
    fireEvent.change(screen.getByRole('combobox'), { target: { value: '' } });
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'save' }));
    await waitFor(() => expect(updateGroupMock).toHaveBeenCalledExactlyOnceWith('custom', null));
    expect(refreshMock).not.toHaveBeenCalled();
    expect(screen.getAllByRole('switch')).toHaveLength(2);
    fireEvent.click(screen.getByRole('button', { name: 'view.cards' }));
    const builtinCard = screen.getByText('builtin').closest('article')!;
    expect(fireEvent.dragStart(builtinCard, { dataTransfer })).toBe(false);
    fireEvent.click(within(builtinCard).getByRole('button', { name: 'editGroup' }));
    expect(toastWarningMock).toHaveBeenLastCalledWith('pluginGroups:readOnly.builtinSkill');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    fireEvent.click(within(screen.getByText('custom').closest('article')!).getByRole('button', { name: 'editGroup' }));
    expect(screen.getByRole('combobox')).toHaveValue('');
    fireEvent.click(screen.getByRole('button', { name: 'cancel' }));
    expect(screen.getByText('custom description')).toBeInTheDocument();
    expect(screen.getAllByRole('switch')).toHaveLength(2);
  });

  it('honors the server shipped flag without relying on a source label', async () => {
    statusMock.mockResolvedValue({ data: [{ ...makeSkill('shipped'), group: 'System', group_readonly: true }] });
    render(<SkillPage />);
    await screen.findByText('shipped');
    const row = screen.getByText('shipped').closest('tr')!;
    const dataTransfer = { setData: vi.fn() };
    expect(fireEvent.dragStart(row, { dataTransfer })).toBe(false);
    expect(dataTransfer.setData).not.toHaveBeenCalled();
    fireEvent.click(within(row).getByRole('button', { name: 'editGroup' }));
    expect(toastWarningMock).toHaveBeenLastCalledWith('pluginGroups:readOnly.system');
    expect(updateGroupMock).not.toHaveBeenCalled();
    fireEvent.keyDown(row, { key: 'm', altKey: true });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'create' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'renameNamed' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'deleteNamed' })).toBeDisabled();
  });

  it.each(['move', 'create'])('rechecks selected Skill ownership before %s', async (operation) => {
    const custom = { ...makeSkill('custom'), group: 'Ops', group_readonly: false };
    statusMock.mockResolvedValue({ data: [custom] });
    listMock.mockResolvedValue({ data: [{ ...custom, group_readonly: true }] });
    render(<SkillPage />);
    await screen.findByText('custom');
    if (operation === 'move') fireEvent.keyDown(screen.getByText('custom').closest('tr')!, { key: 'm', altKey: true });
    else {
      fireEvent.click(screen.getByRole('button', { name: 'create' }));
      fireEvent.change(screen.getByRole('textbox', { name: 'dialog.name' }), { target: { value: 'New' } });
      fireEvent.change(screen.getByRole('combobox'), { target: { value: 'custom' } });
    }
    fireEvent.click(screen.getByRole('button', { name: 'save' }));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('pluginGroups:errors.readOnlyMembers'));
    expect(updateGroupMock).not.toHaveBeenCalled();
  });

  it('keeps the original list columns readable and horizontally scrollable on narrow screens', async () => {
    statusMock.mockResolvedValue({ data: [makeSkill('long-readable-skill-name')] });
    render(<SkillPage />);
    await screen.findByText('long-readable-skill-name');
    const table = screen.getByRole('table');
    expect(table).toHaveClass('min-w-[max(100%,40rem)]');
    expect(table.parentElement).toHaveClass('overflow-x-auto');
    expect(table.parentElement).not.toHaveClass('overflow-hidden');
    expect(within(table).getAllByRole('columnheader').map((cell) => cell.textContent)).toEqual(['类型', '名称', '来源', '启用', '操作']);
    expect(within(table).getByRole('button', { name: 'table.edit' })).toBeEnabled();
  });

  it.each(['create', 'rename'])('checks fresh skill group names before %s writes', async (operation) => {
    const skill = { ...makeSkill('custom'), group: 'Ops' };
    statusMock.mockResolvedValue({ data: [skill] });
    listMock.mockResolvedValue({ data: [skill, { ...makeSkill('new'), group: 'Existing' }] });
    render(<SkillPage />);
    await screen.findByText('custom');
    fireEvent.click(screen.getByRole('button', { name: operation === 'create' ? 'create' : 'renameNamed' }));
    fireEvent.change(screen.getByRole('textbox', { name: 'dialog.name' }), { target: { value: 'Existing' } });
    if (operation === 'create') fireEvent.change(screen.getByRole('combobox'), { target: { value: 'custom' } });
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'save' }));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('pluginGroups:validation.duplicate'));
    expect(updateGroupMock).not.toHaveBeenCalled();
  });

  it.each(['rename', 'delete'])('prechecks newly discovered readonly group members before %s writes', async (operation) => {
    const custom = { ...makeSkill('custom'), group: 'Ops' };
    statusMock.mockResolvedValue({ data: [custom] });
    listMock.mockResolvedValue({ data: [custom, { ...makeSkill('builtin'), source: 'flocks', group: 'Ops' }] });
    render(<SkillPage />);
    await screen.findByText('custom');
    fireEvent.click(screen.getByRole('button', { name: `${operation}Named` }));
    if (operation === 'rename') {
      fireEvent.change(screen.getByRole('textbox', { name: 'dialog.name' }), { target: { value: 'Renamed' } });
      fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'save' }));
    }
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('pluginGroups:errors.readOnlyMembers'));
    expect(updateGroupMock).not.toHaveBeenCalled();
    expect(window.confirm).not.toHaveBeenCalled();
  });

  it('retains click, enable and dependency-install actions in the alternate view', async () => {
    const skill = { ...makeSkill('needs-deps'), eligible: false, missing: ['binary'], install_specs: [{ kind: 'pip', package: 'demo' }] };
    statusMock.mockResolvedValue({ data: [skill] });
    getMock.mockResolvedValue({ data: skill });
    toggleMock.mockResolvedValue({ data: { disabled: true } });
    installDepsMock.mockResolvedValue({ data: { results: [{ success: true }] } });
    render(<SkillPage />);
    await screen.findByText('needs-deps');
    fireEvent.click(screen.getByRole('button', { name: 'view.cards' }));
    const card = screen.getByText('needs-deps').closest('article')!;
    fireEvent.click(within(card).getByRole('switch'));
    await waitFor(() => expect(toggleMock).toHaveBeenCalledWith('needs-deps'));
    fireEvent.click(within(card).getByRole('button', { name: 'eligibility.installDeps' }));
    await waitFor(() => expect(installDepsMock).toHaveBeenCalledWith('needs-deps'));
    fireEvent.click(within(card).getByRole('button', { name: 'table.edit' }));
    await waitFor(() => expect(getMock).toHaveBeenCalledWith('needs-deps'));
    expect(await screen.findByTestId('skill-sheet')).toBeInTheDocument();
  });

  it("leads with the prototype's cards and a way to the hub while the plugin rules are on, keeping a picked list", async () => {
    access.current = { enabled: true, isAdmin: true, pending: 0 };
    statusMock.mockResolvedValue({ data: [makeSkill('ndr-alert-analysis')] });
    const { unmount } = render(<MemoryRouter><SkillPage /></MemoryRouter>);
    expect(await screen.findByTestId('skill-card-ndr-alert-analysis')).toBeInTheDocument();
    expect(screen.queryAllByRole('columnheader')).toHaveLength(0);
    expect(screen.getByRole('link', { name: 'assets.toHub' })).toHaveAttribute('href', '/hub?type=skill');
    // 技能库 and its line on sharing, as the prototype.
    expect(screen.getByText('assets.header.skill.title')).toBeInTheDocument();
    expect(screen.getByText('assets.header.skill.description')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'view.list' }));
    unmount();
    render(<MemoryRouter><SkillPage /></MemoryRouter>);
    await screen.findByText('ndr-alert-analysis');
    expect(screen.getAllByRole('columnheader').length).toBeGreaterThan(0);
  });

  it("re-reads the cards' access with the list when the page is refreshed (a request decided meanwhile shows)", async () => {
    access.current = { enabled: true, isAdmin: false, pending: 0 };
    statusMock.mockResolvedValue({ data: [makeSkill('ndr-alert-analysis')] });
    render(<MemoryRouter><SkillPage /></MemoryRouter>);
    expect(await screen.findByTestId('skill-card-ndr-alert-analysis')).toBeInTheDocument();
    await waitFor(() => expect(summariesMock).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole('button', { name: 'refresh' }));
    await waitFor(() => expect(summariesMock).toHaveBeenCalledTimes(2));
    expect(summariesMock).toHaveBeenLastCalledWith('skill', ['ndr-alert-analysis']);
    await waitFor(() => expect(refreshMock).toHaveBeenCalledTimes(1));
  });

  it('shows the state top-right and switches it from the card action bar', async () => {
    statusMock.mockResolvedValue({ data: [makeSkill('ndr-alert-analysis')] });
    toggleMock.mockResolvedValue({ data: { name: 'ndr-alert-analysis', disabled: true } });
    render(<SkillPage />);
    await screen.findByText('ndr-alert-analysis');
    fireEvent.click(screen.getByRole('button', { name: 'view.cards' }));
    const card = screen.getByTestId('skill-card-ndr-alert-analysis');
    const actionBar = within(card).getByRole('button', { name: 'table.edit' }).parentElement!;

    // The top-right badge is only a state; the switch lives in the action bar.
    expect(within(card).getByText('enabledBadge.enabled').closest('button')).toBeNull();
    const toggle = within(card).getByRole('switch', { name: zhSkill.table.enabled });
    expect(actionBar).toContainElement(toggle);
    expect(toggle).toHaveAttribute('aria-checked', 'true');

    fireEvent.click(toggle);
    await waitFor(() => expect(toggleMock).toHaveBeenCalledWith('ndr-alert-analysis'));
    await waitFor(() => expect(within(card).getByRole('switch')).toHaveAttribute('aria-checked', 'false'));
    expect(within(card).getByText('enabledBadge.disabled')).toBeInTheDocument();
    expect(getMock).not.toHaveBeenCalled();
  });

  it('loads the original full list before whole-group edits and reports exact partial failures', async () => {
    let inventory = [{ ...makeSkill('first'), group: 'Ops' as string | null }, { ...makeSkill('failed'), group: 'Ops' as string | null }];
    statusMock.mockImplementation(async () => ({ data: inventory }));
    listMock.mockImplementation(async () => ({ data: inventory }));
    updateGroupMock.mockImplementation(async (name, group) => {
      if (name === 'failed') throw new Error('write denied');
      inventory = inventory.map((skill) => skill.name === name ? { ...skill, group } : skill);
      return { data: {} };
    });
    render(<SkillPage />);
    await screen.findByText('first');
    fireEvent.click(screen.getByRole('button', { name: 'deleteNamed' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('pluginGroups:errors.partial'));
    expect(tMock).toHaveBeenCalledWith('pluginGroups:errors.failedItem', { item: 'failed', reason: 'write denied' });
    expect(listMock).toHaveBeenCalledOnce();
    expect(updateGroupMock).toHaveBeenCalledTimes(2);
    expect(screen.getByRole('button', { name: 'Ops 1' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'ungrouped 1' })).toBeInTheDocument();
    expect(refreshMock).not.toHaveBeenCalled();
  });

  it('refreshes the list when the window regains focus', async () => {
    statusMock
      .mockResolvedValueOnce({
        data: [makeSkill('skill-alpha')],
      })
      .mockResolvedValueOnce({
        data: [makeSkill('skill-alpha'), makeSkill('skill-beta')],
      });
    refreshMock.mockResolvedValue({ data: { status: 'success' } });

    render(<SkillPage />);

    await waitFor(() => {
      expect(screen.getByText('skill-alpha')).toBeInTheDocument();
    });

    window.dispatchEvent(new Event('focus'));

    await waitFor(() => {
      expect(screen.getByText('skill-beta')).toBeInTheDocument();
    });

    expect(refreshMock).toHaveBeenCalledTimes(1);
    expect(toastErrorMock).not.toHaveBeenCalled();
  });

  it('does not render UI-hidden internal skills', async () => {
    statusMock.mockResolvedValue({
      data: [makeSkill('visible-skill'), makeUiHiddenSkill('workflow-config-guide')],
    });

    render(<SkillPage />);

    await waitFor(() => {
      expect(screen.getByText('visible-skill')).toBeInTheDocument();
    });

    expect(screen.queryByText('workflow-config-guide')).not.toBeInTheDocument();
  });

  it('says a Claude Code skill is regrouped outside Flocks, not that it is built in', async () => {
    statusMock.mockResolvedValue({ data: [{ ...makeSkill('claude-skill'), source: 'claude', group: 'Claude', group_readonly: true }] });
    render(<SkillPage />);
    await screen.findByText('claude-skill');
    const row = screen.getByText('claude-skill').closest('tr')!;
    fireEvent.click(within(row).getByRole('button', { name: 'editGroup' }));
    expect(toastWarningMock).toHaveBeenLastCalledWith('pluginGroups:readOnly.externalSkill');
    expect(updateGroupMock).not.toHaveBeenCalled();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });
});
