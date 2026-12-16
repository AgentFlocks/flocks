import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';

import type { UserNotification } from '@/api/notifications';
import WorkspaceHeader from './WorkspaceHeader';

vi.mock('@/components/pluginAccess/AccessTodoCards', () => ({ default: () => <div data-testid="access-todo-cards" /> }));

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, options?: { count?: number }) => (options?.count !== undefined ? `${key}:${options.count}` : key),
    i18n: { language: 'zh-CN', changeLanguage: vi.fn() },
  }),
}));

function renderHeader(
  accessPending: number,
  {
    accessLinks = false,
    path = '/',
    modulesHidden = false,
    notifications = [] as UserNotification[],
    taskCounts = null as { running: number; queued: number } | null,
  } = {},
) {
  const header = (
    <WorkspaceHeader
      productName="Flocks"
      workspaces={[]}
      currentWorkspace={null}
      onSelectWorkspace={vi.fn()}
      hasUnseenSuites={false}
      notifications={notifications}
      onOpenNotification={vi.fn()}
      taskCounts={taskCounts}
      accessPending={accessPending}
      accessLinks={accessLinks}
      modulesHidden={modulesHidden}
      onOpenShortcuts={vi.fn()}
      onOpenMobileNav={vi.fn()}
    />
  );
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/" element={header} />
        <Route path="/settings/account" element={<>{header}<div>accounts page</div></>} />
        <Route path="/hub" element={<>{header}<div>hub page</div></>} />
        <Route path="/settings/plugin-access" element={<div>approvals page</div>} />
      </Routes>
    </MemoryRouter>,
  );
}

const notice = { id: 'n1', title: 'Report ready', summary: '' } as UserNotification;

describe('WorkspaceHeader bell with the plugin rules on (the v0.5 prototype)', () => {
  it('counts the to-dos on the bell, lists them as cards and leads to the approvals list', async () => {
    const { container } = renderHeader(2, { accessLinks: true });
    expect(container.querySelector('[data-notification-count]')).toHaveTextContent('2');
    expect(container.querySelector('[data-notification-dot]')).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: 'notifications' }));
    expect(screen.getByText('accessTodos:2')).toBeInTheDocument();
    expect(screen.getByTestId('access-todo-cards')).toBeInTheDocument();
    await userEvent.click(screen.getByTestId('access-approvals-link'));
    expect(screen.getByText('approvals page')).toBeInTheDocument();
  });

  it('adds the unread notifications to the count and keeps them in the list', async () => {
    const { container } = renderHeader(1, { accessLinks: true, notifications: [notice] });
    expect(container.querySelector('[data-notification-count]')).toHaveTextContent('2');
    await userEvent.click(screen.getByRole('button', { name: 'notifications' }));
    expect(screen.getByText('Report ready')).toBeInTheDocument();
  });

  it('shows a running task with the dot alone, and the cards say nothing waits', async () => {
    const { container } = renderHeader(0, { accessLinks: true, taskCounts: { running: 1, queued: 0 } });
    expect(container.querySelector('[data-notification-count]')).toBeNull();
    expect(container.querySelector('[data-notification-dot]')).not.toBeNull();
    await userEvent.click(screen.getByRole('button', { name: 'notifications' }));
    expect(screen.getByText('accessTodos:0')).toBeInTheDocument();
    expect(screen.queryByText('noNotifications')).not.toBeInTheDocument();
  });

  it("keeps dev's bell while the rules are off", async () => {
    const { container } = renderHeader(0);
    expect(container.querySelector('[data-notification-count]')).toBeNull();
    expect(container.querySelector('[data-notification-dot]')).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: 'notifications' }));
    expect(screen.getByText('noNotifications')).toBeInTheDocument();
    expect(screen.queryByTestId('access-todo-cards')).not.toBeInTheDocument();
    expect(screen.queryByTestId('access-approvals-link')).not.toBeInTheDocument();
  });
});

describe('WorkspaceHeader 账号与组 pill (the v0.5 prototype)', () => {
  it('leads to the accounts and groups, and from the settings back to the plugin hub', async () => {
    renderHeader(0, { accessLinks: true });
    const accounts = screen.getByTestId('header-accounts-link');
    expect(accounts).toHaveAttribute('title', 'accountsAndGroupsTip');
    expect(accounts).toHaveTextContent('accountsAndGroups');
    await userEvent.click(accounts);
    expect(screen.getByText('accounts page')).toBeInTheDocument();

    expect(screen.queryByTestId('header-accounts-link')).not.toBeInTheDocument();
    const hub = screen.getByTestId('header-hub-link');
    expect(hub).toHaveAttribute('title', 'backToHub');
    await userEvent.click(hub);
    expect(screen.getByText('hub page')).toBeInTheDocument();
    expect(screen.getByTestId('header-accounts-link')).toBeInTheDocument();
  });

  it('is not there with the plugin rules off, nor in a scene opened on its own', () => {
    const off = renderHeader(0);
    expect(screen.queryByTestId('header-accounts-link')).not.toBeInTheDocument();
    off.unmount();
    renderHeader(0, { accessLinks: true, modulesHidden: true });
    expect(screen.queryByTestId('header-accounts-link')).not.toBeInTheDocument();
    expect(screen.queryByTestId('header-hub-link')).not.toBeInTheDocument();
  });
});
