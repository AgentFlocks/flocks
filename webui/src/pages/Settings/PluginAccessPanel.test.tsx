import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import PluginAccessPanel from './PluginAccessPanel';

const { api, toasts } = vi.hoisted(() => ({
  api: {
    requests: vi.fn(),
    approve: vi.fn(),
    reject: vi.fn(),
    cancel: vi.fn(),
    shareTargets: vi.fn(),
    users: vi.fn(),
  },
  toasts: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
}));

vi.mock('@/api/pluginAccess', () => ({ pluginAccessAPI: api }));
vi.mock('@/hooks/usePluginAccessStatus', () => ({
  PLUGIN_ACCESS_CHANGED_EVENT: 'test:access-changed',
  usePluginAccessStatus: () => ({ enabled: true, isAdmin: true, pending: 1 }),
  notifyPluginAccessChanged: () => window.dispatchEvent(new Event('test:access-changed')),
}));
vi.mock('@/components/common/Toast', () => ({ useToast: () => toasts }));
vi.mock('@/components/pluginAccess/PluginDrawer', () => ({
  default: ({ target, initialTab }: { target: { name: string }; initialTab: string }) => (
    <div data-testid="plugin-drawer">{target.name}:{initialTab}</div>
  ),
}));
// Options show in the text, so a test sees what a label was given.
vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, options?: Record<string, unknown>) => {
      const shown = Object.entries(options ?? {}).filter(([name]) => name !== 'defaultValue');
      return shown.length ? `${key}(${shown.map(([name, value]) => `${name}=${value}`).join(',')})` : key;
    },
    ready: true,
    i18n: { language: 'zh-CN' },
  }),
}));

const shareAll = {
  id: 'r1', kind: 'share', type: 'skill', plugin_id: 'notes', plugin_name: 'Notes',
  requester_id: 'u2', requester_name: 'Bo', proposed_grants: [{ subject: { kind: 'all' }, level: 'use' }],
  note: 'team', status: 'pending', created_at: 1_764_000_000_000, canDecide: true, canCancel: false,
};
const transfer = {
  id: 't1', kind: 'transfer', type: 'workflow', plugin_id: 'triage', plugin_name: 'Triage',
  requester_id: 'u3', requester_name: 'Al', target_user_id: 'u1', target_user_name: 'Me', proposed_grants: [],
  note: 'leaving', status: 'pending', created_at: 1_764_000_000_000, canDecide: true, canCancel: false, sharesKept: 2,
};

function row(list: HTMLElement, name: string): HTMLElement {
  return within(list).getByText(name).closest('tr') as HTMLElement;
}

describe('PluginAccessPanel (权限审批)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.requests.mockResolvedValue({ data: [shareAll] });
    api.approve.mockResolvedValue({ data: { ...shareAll, status: 'approved' } });
    api.reject.mockResolvedValue({ data: { ...shareAll, status: 'rejected' } });
    api.shareTargets.mockResolvedValue({ data: [{ id: 'g1', name: 'Analysts', description: '', memberCount: 1 }] });
    api.users.mockResolvedValue({ data: [{ id: 'u2', name: 'Bo', role: 'member', active: true }] });
  });

  it('is the prototype page: its title and description, one list, no tabs', async () => {
    render(<PluginAccessPanel />);
    expect(screen.getByRole('heading', { name: 'panel.title' })).toBeInTheDocument();
    expect(screen.getByText('panel.description')).toBeInTheDocument();
    await screen.findByTestId('access-requests');
    expect(screen.queryByRole('tab')).not.toBeInTheDocument();
    expect(screen.getByText('requests.total(count=1)')).toBeInTheDocument();
    expect(screen.getByText('requests.pendingCount(count=1)')).toBeInTheDocument();
  });

  it('approves a share with everyone in one click', async () => {
    render(<PluginAccessPanel />);
    const list = await screen.findByTestId('access-requests');
    const share = row(list, 'Notes');
    expect(within(share).getByText('requests.kind.shareAll')).toBeInTheDocument();
    // The kind already says 全员; the column names only who asked, as the prototype does.
    expect(within(share).getByText('Bo')).toBeInTheDocument();
    expect(within(share).getByText('requests.status.pending')).toBeInTheDocument();

    await userEvent.click(within(share).getByRole('button', { name: 'requests.approve' }));
    await waitFor(() => expect(api.approve).toHaveBeenCalledWith('r1'));
    expect(toasts.success).toHaveBeenCalledWith('requests.done.approve');
    // The decision reloads every list that shows it, this one included.
    await waitFor(() => expect(api.requests).toHaveBeenCalledTimes(2));
  });

  it('calls a share with a group (code inside) a 共享审批', async () => {
    api.requests.mockResolvedValue({ data: [{ ...shareAll, proposed_grants: [{ subject: { kind: 'group', id: 'g1' }, level: 'use' }] }] });
    render(<PluginAccessPanel />);
    const list = await screen.findByTestId('access-requests');
    expect(within(row(list, 'Notes')).getByText('requests.kind.share')).toBeInTheDocument();
    expect(await within(list).findByText('Bo → Analysts · level.use')).toBeInTheDocument();
  });

  it('rejects at once, as the prototype does', async () => {
    render(<PluginAccessPanel />);
    const list = await screen.findByTestId('access-requests');
    await userEvent.click(within(row(list, 'Notes')).getByRole('button', { name: 'requests.reject' }));
    await waitFor(() => expect(api.reject).toHaveBeenCalledWith('r1'));
    expect(toasts.success).toHaveBeenCalledWith('requests.done.reject');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('offers a transfer to its receiver with 拒绝 / 确认接收 and says how many shares go with it', async () => {
    api.requests.mockResolvedValue({ data: [transfer] });
    api.approve.mockResolvedValue({ data: { ...transfer, status: 'approved' } });
    render(<PluginAccessPanel />);
    const list = await screen.findByTestId('access-requests');
    const offer = row(list, 'Triage');
    expect(within(offer).getByText('requests.kind.transfer')).toBeInTheDocument();
    expect(within(offer).getByText('Al → Me')).toBeInTheDocument();
    expect(within(offer).getByText('leavingrequests.sharesKept(count=2)')).toBeInTheDocument();
    expect(within(offer).getByText('requests.transferStatus.pending')).toBeInTheDocument();
    expect(within(offer).getByRole('button', { name: 'requests.refuse' })).toBeInTheDocument();
    await userEvent.click(within(offer).getByRole('button', { name: 'requests.accept' }));
    await waitFor(() => expect(api.approve).toHaveBeenCalledWith('t1'));
    expect(toasts.success).toHaveBeenCalledWith('requests.done.accept');
  });

  it('says whom a row waits for, and lets the requester withdraw it', async () => {
    api.requests.mockResolvedValue({
      data: [
        { ...shareAll, id: 'mine', kind: 'use', plugin_name: 'EDR', proposed_grants: [], canDecide: false, canCancel: true },
        { ...transfer, id: 'given', plugin_name: 'Given', target_user_name: 'Cy', canDecide: false, canCancel: true },
        { ...shareAll, id: 'old', plugin_name: 'Old', status: 'rejected', canDecide: false },
        { ...transfer, id: 'moved', plugin_name: 'Moved', status: 'approved', canDecide: false },
      ],
    });
    render(<PluginAccessPanel />);
    const list = await screen.findByTestId('access-requests');
    expect(within(row(list, 'EDR')).getByText('requests.waiting')).toBeInTheDocument();
    expect(within(row(list, 'EDR')).getByText('requests.kind.use')).toBeInTheDocument();
    expect(within(row(list, 'Given')).getByText('requests.waitingFor(name=Cy)')).toBeInTheDocument();
    expect(within(row(list, 'Old')).getByText('requests.status.rejected')).toBeInTheDocument();
    expect(within(row(list, 'Old')).getByText('requests.closed')).toBeInTheDocument();
    expect(within(row(list, 'Moved')).getByText('requests.transferStatus.approved')).toBeInTheDocument();
    // The requester takes back what nobody has decided yet (a transfer sent by mistake too); the rest are closed.
    expect(within(list).queryAllByRole('button').map((button) => button.textContent))
      .toEqual(['EDR', 'requests.cancel', 'Given', 'requests.cancel', 'Old', 'Moved']);
    api.cancel.mockResolvedValue({ data: { status: 'cancelled' } });
    await userEvent.click(within(row(list, 'Given')).getByRole('button', { name: 'requests.cancel' }));
    await waitFor(() => expect(api.cancel).toHaveBeenCalledWith('given'));
    expect(toasts.success).toHaveBeenCalledWith('requests.done.cancel');
  });

  it('shows a request of the last day by how long ago it came, an older one by its date', async () => {
    const recent = { ...shareAll, id: 'r2', plugin_name: 'Fresh', created_at: Date.now() - 10 * 60_000 };
    api.requests.mockResolvedValue({ data: [recent, shareAll] });
    render(<PluginAccessPanel />);
    const list = await screen.findByTestId('access-requests');
    const fresh = within(row(list, 'Fresh')).getByText(/10\s?分钟前/);
    expect(fresh.closest('td')).toHaveAttribute('title', expect.stringMatching(/\d+月\d+日 \d{2}:\d{2}/));
    expect(within(row(list, 'Notes')).getByText(/2025年11月2[45]日/)).toBeInTheDocument();
  });

  it('says so when an approval no longer applies', async () => {
    api.approve.mockResolvedValue({
      data: { ...shareAll, status: 'invalid', decision_note: '插件的所有者或授权在申请之后变了' },
    });
    render(<PluginAccessPanel />);
    const list = await screen.findByTestId('access-requests');
    await userEvent.click(within(list).getByRole('button', { name: 'requests.approve' }));
    await waitFor(() => expect(toasts.warning).toHaveBeenCalledWith('requests.done.invalid', '插件的所有者或授权在申请之后变了'));
    expect(toasts.success).not.toHaveBeenCalled();
  });

  it('narrows the list by status without asking the server again, and says when nothing is left', async () => {
    api.requests.mockResolvedValue({ data: [shareAll, { ...shareAll, id: 'r2', plugin_name: 'Old', status: 'rejected', canDecide: false }] });
    render(<PluginAccessPanel />);
    const list = await screen.findByTestId('access-requests');
    const status = screen.getByRole('combobox', { name: 'requests.filterLabel' });
    expect(within(status).getAllByRole('option').map((option) => option.textContent)).toEqual([
      'requests.filter.all(count=2)', 'requests.filter.pending(count=1)', 'requests.filter.done(count=1)',
    ]);
    await userEvent.selectOptions(status, 'pending');
    expect(within(list).queryByText('Old')).not.toBeInTheDocument();
    await userEvent.selectOptions(status, 'done');
    expect(within(list).queryByText('Notes')).not.toBeInTheDocument();
    expect(within(list).getByText('Old')).toBeInTheDocument();
    expect(api.requests).toHaveBeenCalledTimes(1);

    api.requests.mockResolvedValue({ data: [shareAll] });
    act(() => { window.dispatchEvent(new Event('test:access-changed')); });
    expect(await within(list).findByText('requests.empty')).toBeInTheDocument();
  });

  it('opens the plugin on its access tab from its name', async () => {
    render(<PluginAccessPanel />);
    const list = await screen.findByTestId('access-requests');
    await userEvent.click(within(list).getByRole('button', { name: 'Notes' }));
    expect(screen.getByTestId('plugin-drawer')).toHaveTextContent('Notes:access');
  });
});
