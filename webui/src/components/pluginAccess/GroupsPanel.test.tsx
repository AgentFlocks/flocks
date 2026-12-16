import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import GroupsPanel from './GroupsPanel';

const { api, confirm, toasts } = vi.hoisted(() => ({
  api: {
    groups: vi.fn(),
    groupImpact: vi.fn(),
    groupPlugins: vi.fn(),
    updateGroup: vi.fn(),
    deleteGroup: vi.fn(),
    createGroup: vi.fn(),
    users: vi.fn(),
  },
  confirm: vi.fn(),
  toasts: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
}));

vi.mock('@/api/pluginAccess', () => ({ pluginAccessAPI: api }));
vi.mock('@/hooks/usePluginAccessStatus', () => ({ notifyPluginAccessChanged: vi.fn() }));
vi.mock('@/components/common/Toast', () => ({ useToast: () => toasts }));
vi.mock('@/components/common/ConfirmDialog', () => ({ requestConfirm: confirm }));
vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key: string) => key, ready: true, i18n: { language: 'zh-CN' } }),
}));

const group = {
  id: 'g1', name: 'Analysts', description: 'SOC', members: ['u2'], memberNames: { u2: 'Bo' }, disabled: false, pluginCount: 2,
};

describe('GroupsPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.groups.mockResolvedValue({ data: [group] });
    api.groupImpact.mockResolvedValue({ data: { members: 1, plugins: 2 } });
    api.users.mockResolvedValue({ data: [{ id: 'u2', name: 'Bo', role: 'member', active: true }] });
  });

  it('asks before disabling a group and says what it touches', async () => {
    confirm.mockResolvedValue(true);
    api.updateGroup.mockResolvedValue({ data: { ...group, disabled: true } });
    render(<GroupsPanel isAdmin />);
    await screen.findByText('Analysts');
    await userEvent.click(screen.getByRole('button', { name: 'groups.disable' }));
    await waitFor(() => expect(api.updateGroup).toHaveBeenCalledWith('g1', { disabled: true }));
    expect(confirm).toHaveBeenCalledWith(expect.objectContaining({ description: 'groups.disableImpact' }));
  });

  it('keeps the group when the delete is not confirmed', async () => {
    confirm.mockResolvedValue(false);
    render(<GroupsPanel isAdmin />);
    await screen.findByText('Analysts');
    await userEvent.click(screen.getByRole('button', { name: /groups.delete/ }));
    await waitFor(() => expect(confirm).toHaveBeenCalled());
    expect(api.deleteGroup).not.toHaveBeenCalled();
  });

  it('shows a member their own groups, read only', async () => {
    render(<GroupsPanel isAdmin={false} />);
    await screen.findByText('Analysts');
    expect(screen.queryByRole('button', { name: 'groups.disable' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /groups.create/ })).not.toBeInTheDocument();
  });
});
