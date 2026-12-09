import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { TFunction } from 'i18next';
import { describe, expect, it, vi } from 'vitest';

import PluginRowActions from './RowActions';

const t = ((key: string) => key) as unknown as TFunction;

type Access = Parameters<typeof PluginRowActions>[0]['access'];

function renderActions(access: Partial<Access>, props: { admin?: boolean; installed?: boolean; compact?: boolean } = {}) {
  const handlers = { onOpenAccess: vi.fn(), onUse: vi.fn(), onRequest: vi.fn() };
  const view = render(
    <PluginRowActions
      t={t}
      access={{ level: 'use', ownership: 'official', isOwner: false, canManage: false, requested: false, ...access }}
      admin={props.admin ?? false}
      installed={props.installed}
      compact={props.compact}
      hubActions={<button type="button">hub-uninstall</button>}
      {...handlers}
    />,
  );
  const names = () => screen.queryAllByRole('button').map((button) => button.textContent);
  return { ...handlers, names, view };
}

describe('PluginRowActions (the prototype\'s renderPluginActionButtons)', () => {
  it('gives an admin 授权 and the hub\'s buttons on an official plugin', async () => {
    const { names, onOpenAccess } = renderActions({ level: 'edit', canManage: true }, { admin: true });
    expect(names()).toEqual(['actions.grant', 'hub-uninstall']);
    expect(screen.getByRole('button', { name: 'actions.grant' })).toHaveAttribute('title', 'actions.grantTip');
    await userEvent.click(screen.getByRole('button', { name: 'actions.grant' }));
    expect(onOpenAccess).toHaveBeenCalled();
  });

  it('gives an admin only 授权 on a colleague\'s plugin, and the owner 共享 and 去使用', async () => {
    const colleague = renderActions({ level: 'view', ownership: 'personal' }, { admin: true });
    expect(colleague.names()).toEqual(['actions.grant']);
    expect(screen.getByRole('button', { name: 'actions.grant' })).toHaveAttribute('title', 'actions.grantPersonalTip');
    colleague.view.unmount();

    const own = renderActions({ level: 'edit', ownership: 'personal', isOwner: true, canManage: true });
    expect(own.names()).toEqual(['actions.share', 'actions.use']);
    await userEvent.click(screen.getByRole('button', { name: 'actions.use' }));
    expect(own.onUse).toHaveBeenCalled();
  });

  it('lets a member ask for what they can only see, and shows 已申请 while it waits', async () => {
    const asking = renderActions({ level: 'view' });
    await userEvent.click(screen.getByRole('button', { name: 'actions.request' }));
    expect(asking.onRequest).toHaveBeenCalled();
    asking.view.unmount();

    renderActions({ level: 'view', requested: true });
    expect(screen.getByRole('button', { name: 'actions.requested' })).toBeDisabled();
  });

  it('shows nothing to go and use before it is installed, nor to a member with no access', () => {
    const notInstalled = renderActions({ level: 'use' }, { installed: false });
    expect(notInstalled.names()).toEqual([]);
    notInstalled.view.unmount();
    const none = renderActions({ level: 'none' });
    expect(none.names()).toEqual([]);
  });

  it('leaves 授权 and 共享 to the drawer\'s own tab when compact', () => {
    const official = renderActions({ level: 'edit', canManage: true }, { admin: true, compact: true });
    expect(official.names()).toEqual(['hub-uninstall']);
    official.view.unmount();
    const own = renderActions({ level: 'edit', ownership: 'personal', isOwner: true, canManage: true }, { compact: true });
    expect(own.names()).toEqual(['actions.use']);
  });
});
