import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { TFunction } from 'i18next';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { PluginAccessView } from '@/api/pluginAccess';
import AddGrantModal from './AddGrantModal';

const { api } = vi.hoisted(() => ({
  api: { users: vi.fn(), groups: vi.fn(), shareTargets: vi.fn(), plugin: vi.fn() },
}));

vi.mock('@/api/pluginAccess', () => ({ pluginAccessAPI: api }));
vi.mock('react-i18next', () => ({
  Trans: ({ i18nKey, values }: { i18nKey: string; values?: Record<string, unknown> }) => <>{`${i18nKey}:${String(values?.count)}:${String(values?.names)}`}</>,
}));

const t = ((key: string, opts?: Record<string, unknown>) => (opts?.name ? `${key}:${String(opts.name)}` : key)) as unknown as TFunction;

function view(extra: Partial<PluginAccessView> = {}): PluginAccessView {
  return {
    type: 'workflow', id: 'triage', name: 'Triage', enabled: true, hasCode: false, risk: 'low',
    ownership: 'official', ownerId: null, ownerName: null, level: 'edit', source: '', requested: false,
    canManage: true, canEdit: true, isOwner: false, hasRule: true, everyoneByDefault: false, grants: [],
    ...extra,
  };
}

const users = [
  { id: 'u1', name: 'Ann', role: 'admin', active: true },
  { id: 'u2', name: 'Bo', role: 'member', active: true },
  { id: 'u3', name: 'Cy', role: 'member', active: true },
  { id: 'u4', name: 'Gone', role: 'member', active: false },
];

const target = () => screen.getByRole('combobox', { name: /addGrant.target/ });

describe('AddGrantModal (the v0.5 prototype\'s 添加授权对象)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.users.mockResolvedValue({ data: users });
    api.groups.mockResolvedValue({ data: [
      { id: 'g0', name: 'Old', description: '', members: [], memberNames: {}, disabled: true, pluginCount: 0 },
      { id: 'g1', name: 'Analysts', description: '', members: ['u2'], memberNames: {}, disabled: false, pluginCount: 1 },
      { id: 'g2', name: 'Red team', description: '', members: ['u2', 'u3'], memberNames: {}, disabled: false, pluginCount: 0 },
    ] });
    api.shareTargets.mockResolvedValue({ data: [{ id: 'g1', name: 'Analysts', description: '', memberCount: 1 }] });
  });

  it('opens an admin on the first group without a grant, offers 不可见, and keeps 可编辑 for personal skills and agents', async () => {
    const onSubmit = vi.fn().mockResolvedValue(undefined);
    render(<AddGrantModal t={t} view={view()} name="Triage" admin deps={[]} existing={['group:g1']} onClose={vi.fn()} onSubmit={onSubmit} />);

    await waitFor(() => expect(target()).toHaveValue('group:g2'));
    expect(screen.getByRole('option', { name: 'addGrant.groupDisabledOption:Old' })).toBeInTheDocument();
    // Colleagues are listed to an admin, the ones who left are not.
    expect(screen.getByRole('option', { name: 'Bo' })).toHaveValue('user:u2');
    expect(screen.queryByRole('option', { name: 'Gone' })).not.toBeInTheDocument();
    expect(screen.getByRole('radio', { name: /addGrant.tiers.deny.name/ })).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: /addGrant.tiers.use.name/ })).toBeChecked();
    expect(screen.getByRole('radio', { name: /addGrant.tiers.edit.name/ })).toBeDisabled();
    expect(screen.getByText('addGrant.tiers.edit.descOfficial')).toBeInTheDocument();

    await userEvent.click(screen.getByRole('radio', { name: /addGrant.tiers.view.name/ }));
    await userEvent.click(screen.getByRole('button', { name: 'addGrant.save' }));
    expect(onSubmit).toHaveBeenCalledWith({ subject: { kind: 'group', id: 'g2' }, level: 'view', deps: [] });
  });

  it('names the dependencies the subject cannot use yet and opens them in the same step', async () => {
    api.plugin.mockImplementation((type: string, id: string) => Promise.resolve({ data: {
      helper: view({ type: 'skill', id: 'helper', name: 'Helper', grants: [{ subject: { kind: 'group', id: 'g9' }, level: 'use', label: 'X', inactive: false, members: 1 }] }),
      scanner: view({ type: 'tool', id: 'scanner', name: 'Scanner', grants: [{ subject: { kind: 'all' }, level: 'use', label: '全员', inactive: false, members: 3 }] }),
      open: view({ type: 'tool', id: 'open', name: 'Open', hasRule: false, everyoneByDefault: true }),
      hidden: view({ type: 'tool', id: 'hidden', name: 'Hidden', grants: [{ subject: { kind: 'group', id: 'g2' }, level: 'deny', label: 'Red team', inactive: false, members: 2 }] }),
    }[id] ?? view({ type: type as PluginAccessView['type'], id }) }));
    const onSubmit = vi.fn().mockResolvedValue(undefined);
    const deps = [
      { type: 'skill' as const, id: 'helper' },
      { type: 'tool' as const, id: 'scanner' },
      { type: 'tool' as const, id: 'open' },
      { type: 'tool' as const, id: 'hidden' },
    ];
    render(<AddGrantModal t={t} view={view()} name="Triage" admin deps={deps} existing={['group:g1']} onClose={vi.fn()} onSubmit={onSubmit} />);

    // 全员 and no rule cover it; a grant to another group or a 不可见 does not.
    expect(await screen.findByTestId('add-grant-missing-deps')).toHaveTextContent('addGrant.missingDeps:2:Helper、Hidden');
    expect(screen.getByRole('checkbox', { name: 'addGrant.autoDeps' })).toBeChecked();
    await userEvent.click(screen.getByRole('button', { name: 'addGrant.save' }));
    expect(onSubmit).toHaveBeenLastCalledWith({
      subject: { kind: 'group', id: 'g2' }, level: 'use', deps: [{ type: 'skill', id: 'helper' }, { type: 'tool', id: 'hidden' }],
    });

    await userEvent.click(screen.getByRole('checkbox', { name: 'addGrant.autoDeps' }));
    await userEvent.click(screen.getByRole('button', { name: 'addGrant.save' }));
    expect(onSubmit).toHaveBeenLastCalledWith(expect.objectContaining({ deps: [] }));

    // 仅可见 calls nothing; the admins' role uses official plugins anyway.
    await userEvent.click(screen.getByRole('radio', { name: /addGrant.tiers.view.name/ }));
    expect(screen.queryByTestId('add-grant-missing-deps')).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole('radio', { name: /addGrant.tiers.use.name/ }));
    await userEvent.selectOptions(target(), 'role:admin');
    expect(screen.queryByTestId('add-grant-missing-deps')).not.toBeInTheDocument();
  });

  it('opens the plugin a run checks once, however many of its tools the workflow calls', async () => {
    // The server answers a tool a node calls with the plugin that provides it.
    const virustotal = view({ type: 'tool', id: 'virustotal', name: 'virustotal', grants: [] });
    api.plugin.mockResolvedValue({ data: virustotal });
    const onSubmit = vi.fn().mockResolvedValue(undefined);
    const deps = [{ type: 'tool' as const, id: 'virustotal_ip_query' }, { type: 'tool' as const, id: 'virustotal_url_query' }];
    render(<AddGrantModal t={t} view={view()} name="Triage" admin deps={deps} existing={['group:g1']} onClose={vi.fn()} onSubmit={onSubmit} />);

    expect(await screen.findByTestId('add-grant-missing-deps')).toHaveTextContent('addGrant.missingDeps:1:virustotal');
    await userEvent.click(screen.getByRole('button', { name: 'addGrant.save' }));
    expect(onSubmit).toHaveBeenLastCalledWith({ subject: { kind: 'group', id: 'g2' }, level: 'use', deps: [{ type: 'tool', id: 'virustotal' }] });
  });

  it('sends a member\'s share to everyone for approval, and lets them grant 可编辑 on their own skill', async () => {
    const onSubmit = vi.fn().mockResolvedValue(undefined);
    render(
      <AddGrantModal
        t={t}
        view={view({ type: 'skill', ownership: 'personal', ownerId: 'u2', ownerName: 'Bo', isOwner: true })}
        name="Notes"
        admin={false}
        deps={[{ type: 'tool', id: 'scanner' }]}
        existing={[]}
        onClose={vi.fn()}
        onSubmit={onSubmit}
      />,
    );

    // The groups they may share with, the colleagues but not themselves; no 不可见.
    await waitFor(() => expect(target()).toHaveValue('group:g1'));
    expect(api.groups).not.toHaveBeenCalled();
    expect(api.plugin).not.toHaveBeenCalled();
    expect(screen.queryByRole('option', { name: 'Bo' })).not.toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'Cy' })).toBeInTheDocument();
    expect(screen.queryByRole('radio', { name: /addGrant.tiers.deny.name/ })).not.toBeInTheDocument();
    expect(screen.getByRole('radio', { name: /addGrant.tiers.edit.name/ })).toBeEnabled();
    expect(screen.getByRole('button', { name: 'addGrant.save' })).toBeInTheDocument();

    await userEvent.selectOptions(target(), 'role:member');
    expect(screen.getByText('addGrant.approvalHint')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('radio', { name: /addGrant.tiers.edit.name/ }));
    await userEvent.click(screen.getByRole('button', { name: 'addGrant.submit' }));
    expect(onSubmit).toHaveBeenCalledWith({ subject: { kind: 'role', id: 'member' }, level: 'edit', deps: [] });
  });

  it('says a member\'s plugin with code goes to an admin, and keeps 可编辑 off it', async () => {
    render(
      <AddGrantModal
        t={t}
        view={view({ type: 'tool', ownership: 'personal', ownerId: 'u2', isOwner: true, hasCode: true })}
        name="Probe"
        admin={false}
        deps={[]}
        existing={[]}
        onClose={vi.fn()}
        onSubmit={vi.fn()}
      />,
    );
    await waitFor(() => expect(target()).toHaveValue('group:g1'));
    expect(screen.getByText('addGrant.codeHint')).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: /addGrant.tiers.edit.name/ })).toBeDisabled();
    expect(screen.getByText('addGrant.tiers.edit.descCode')).toBeInTheDocument();
  });
});
