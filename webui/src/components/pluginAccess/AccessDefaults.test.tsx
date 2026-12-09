import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import AccessDefaults from './AccessDefaults';

const { api, toasts } = vi.hoisted(() => ({
  api: { settings: vi.fn(), saveSettings: vi.fn() },
  toasts: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
}));

vi.mock('@/api/pluginAccess', () => ({ pluginAccessAPI: api }));
vi.mock('@/hooks/usePluginAccessStatus', () => ({ notifyPluginAccessChanged: vi.fn() }));
vi.mock('@/components/common/Toast', () => ({ useToast: () => toasts }));
vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key: string) => key, ready: true, i18n: { language: 'zh-CN' } }),
}));

describe('AccessDefaults (安全配置)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.settings.mockResolvedValue({ data: { new_plugin_default: 'all', members_can_discover: true } });
    api.saveSettings.mockImplementation((body) => Promise.resolve({ data: body }));
  });

  it('saves the install policy as soon as one is picked, as the prototype', async () => {
    render(<AccessDefaults />);
    expect(await screen.findByRole('radio', { name: /security.install.all/ })).toBeChecked();
    await userEvent.click(screen.getByRole('radio', { name: /security.install.none/ }));
    await waitFor(() => expect(api.saveSettings).toHaveBeenCalledWith({ new_plugin_default: 'none', members_can_discover: true }));
    expect(toasts.success).toHaveBeenCalledWith('security.installSaved');
    expect(screen.getByRole('radio', { name: /security.install.none/ })).toBeChecked();
  });

  it('turns member discovery off in one click', async () => {
    render(<AccessDefaults />);
    await userEvent.click(await screen.findByRole('checkbox', { name: 'security.discoverLabel' }));
    await waitFor(() => expect(api.saveSettings).toHaveBeenCalledWith({ new_plugin_default: 'all', members_can_discover: false }));
    expect(toasts.success).toHaveBeenCalledWith('security.discoverOff');
    expect(screen.getByRole('checkbox', { name: 'security.discoverLabel' })).not.toBeChecked();
  });

  it('puts the choice back and says why when saving fails', async () => {
    api.saveSettings.mockRejectedValue({ response: { status: 403, data: { detail: '只有管理员能改' } } });
    render(<AccessDefaults />);
    await userEvent.click(await screen.findByRole('radio', { name: /security.install.none/ }));
    await waitFor(() => expect(toasts.error).toHaveBeenCalledWith('security.failed', '只有管理员能改'));
    expect(screen.getByRole('radio', { name: /security.install.all/ })).toBeChecked();
  });
});
