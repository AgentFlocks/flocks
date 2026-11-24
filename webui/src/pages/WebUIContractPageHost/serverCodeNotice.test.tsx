import { StrictMode, type ReactNode } from 'react';
import { act, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { setupSSEMock } from '@/test/mocks/sse';
import { ToastProvider } from '@/components/common/Toast';
import { PaneActiveContext } from '@/components/layout/PaneActiveContext';
import { AuthContext, type AuthContextValue } from '@/contexts/authState';

const { getMock, markSeenMock, loadBundleMock } = vi.hoisted(() => ({
  getMock: vi.fn(),
  markSeenMock: vi.fn(),
  loadBundleMock: vi.fn(),
}));

vi.mock('@/api/webuiContractPages', () => ({
  webuiContractPagesAPI: { get: getMock, markServerCodeSeen: markSeenMock },
}));

vi.mock('@/api/client', () => ({
  getApiBase: () => 'https://api.example.test',
}));

vi.mock('./runtime', () => ({
  loadWebUIContractPageBundle: loadBundleMock,
}));

import i18n from '@/i18n';
import PageRuntimeHost from './PageRuntimeHost';
import { resetServerCodeNotices } from './serverCodeNotice';

const UPDATED = '页面服务端代码已更新';

function MockPage() {
  return <button type="button">页面里的按钮</button>;
}

function answer(updated: boolean, pageId = 'scene-page', codeSha256 = 'v2') {
  return { data: { pageId, codeSha256, updated } };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

function Shell({ user = 'usr-a', visible = true, children }: { user?: string | null; visible?: boolean; children: ReactNode }) {
  const value = { user: user ? { id: user, username: `${user}-name`, role: 'member' } : null } as unknown as AuthContextValue;
  return (
    <AuthContext.Provider value={value}>
      <ToastProvider>
        <PaneActiveContext.Provider value={visible}>{children}</PaneActiveContext.Provider>
      </ToastProvider>
    </AuthContext.Provider>
  );
}

function host(pageId = 'scene-page') {
  return <PageRuntimeHost pageId={pageId} initialBuildHash="build-1" />;
}

async function pageShown() {
  await screen.findByRole('button', { name: '页面里的按钮' });
}

describe('PageRuntimeHost server code notice', () => {
  setupSSEMock();

  beforeEach(async () => {
    vi.clearAllMocks();
    resetServerCodeNotices();
    loadBundleMock.mockResolvedValue(MockPage);
    await i18n.changeLanguage('zh-CN');
  });

  it('says once, bottom right and without blocking the page, that the server code changed', async () => {
    markSeenMock.mockResolvedValue(answer(true));
    render(<Shell>{host()}</Shell>);

    const toast = await screen.findByText(UPDATED);
    expect(markSeenMock).toHaveBeenCalledTimes(1);
    expect(markSeenMock).toHaveBeenCalledWith('scene-page');
    // Clear of the page's header actions, and legible on the dark theme too.
    expect(toast.closest('.bottom-4')).not.toBeNull();
    expect(toast.closest('.top-\\[4\\.25rem\\]')).toBeNull();
    expect(toast.closest('[role="status"]')).toHaveClass('dark:text-rose-300');
    // Clicks and drags go through the card to the page; only its close button takes them.
    expect(toast.closest('.pointer-events-none.rounded-lg')).not.toBeNull();
    expect(screen.getByRole('button', { name: '关闭' })).toHaveClass('pointer-events-auto');
    expect(await screen.findByRole('button', { name: '页面里的按钮' })).toBeEnabled();
  });

  it('says nothing when the server has nothing new for this user (first visit, same version)', async () => {
    markSeenMock.mockResolvedValue(answer(false));
    render(<Shell>{host()}</Shell>);
    await pageShown();
    await waitFor(() => expect(markSeenMock).toHaveBeenCalledTimes(1));
    await act(async () => {});
    expect(screen.queryByText(UPDATED)).not.toBeInTheDocument();
  });

  it('leaves the page alone when the check fails or nobody is signed in', async () => {
    markSeenMock.mockRejectedValueOnce(new Error('network down'));
    const failed = render(<Shell>{host()}</Shell>);
    await pageShown();
    await waitFor(() => expect(markSeenMock).toHaveBeenCalledTimes(1));
    await act(async () => {});
    expect(screen.queryByText(UPDATED)).not.toBeInTheDocument();
    failed.unmount();

    render(<Shell user={null}>{host()}</Shell>);
    await pageShown();
    expect(markSeenMock).toHaveBeenCalledTimes(1);
  });

  it('checks when a kept-alive page comes back into view, not while it is hidden', async () => {
    markSeenMock.mockResolvedValue(answer(false));
    const view = render(<Shell visible={false}>{host()}</Shell>);
    await pageShown();
    await act(async () => {});
    expect(markSeenMock).not.toHaveBeenCalled();

    view.rerender(<Shell visible>{host()}</Shell>);
    await waitFor(() => expect(markSeenMock).toHaveBeenCalledTimes(1));

    // Hidden, the page's server code changes, and the user comes back to it.
    view.rerender(<Shell visible={false}>{host()}</Shell>);
    markSeenMock.mockResolvedValue(answer(true));
    view.rerender(<Shell visible>{host()}</Shell>);
    expect(await screen.findByText(UPDATED)).toBeInTheDocument();
    expect(markSeenMock).toHaveBeenCalledTimes(2);
  });

  it('keeps an answer that comes back after the user left the page until the page is in view again', async () => {
    const late = deferred<ReturnType<typeof answer>>();
    markSeenMock.mockReturnValueOnce(late.promise);
    const view = render(<Shell>{host()}</Shell>);
    await pageShown();
    await waitFor(() => expect(markSeenMock).toHaveBeenCalledTimes(1));

    view.rerender(<Shell visible={false}>{host()}</Shell>);
    await act(async () => { late.resolve(answer(true)); });
    expect(screen.queryByText(UPDATED)).not.toBeInTheDocument();

    markSeenMock.mockResolvedValue(answer(false)); // the server already counted it as told
    view.rerender(<Shell visible>{host()}</Shell>);
    expect(await screen.findByText(UPDATED)).toBeInTheDocument();
    expect(screen.getAllByText(UPDATED)).toHaveLength(1);
  });

  it('drops a kept notice when the page went back to a version the user already saw', async () => {
    const late = deferred<ReturnType<typeof answer>>();
    markSeenMock.mockReturnValueOnce(late.promise);
    const view = render(<Shell>{host()}</Shell>);
    await pageShown();
    view.rerender(<Shell visible={false}>{host()}</Shell>);
    await act(async () => { late.resolve(answer(true, 'scene-page', 'v2')); });

    // Rolled back to v1 meanwhile, which this user had met: nothing to say.
    markSeenMock.mockResolvedValue(answer(false, 'scene-page', 'v1'));
    view.rerender(<Shell visible>{host()}</Shell>);
    await waitFor(() => expect(markSeenMock).toHaveBeenCalledTimes(2));
    await act(async () => {});
    expect(screen.queryByText(UPDATED)).not.toBeInTheDocument();
  });

  it('says it once when a kept notice meets a newer version on the way back', async () => {
    const late = deferred<ReturnType<typeof answer>>();
    markSeenMock.mockReturnValueOnce(late.promise);
    const view = render(<Shell>{host()}</Shell>);
    await pageShown();
    view.rerender(<Shell visible={false}>{host()}</Shell>);
    await act(async () => { late.resolve(answer(true, 'scene-page', 'v2')); });

    markSeenMock.mockResolvedValue(answer(true, 'scene-page', 'v3'));
    view.rerender(<Shell visible>{host()}</Shell>);
    expect(await screen.findByText(UPDATED)).toBeInTheDocument();
    await act(async () => {});
    expect(screen.getAllByText(UPDATED)).toHaveLength(1);
  });

  it('does not show one page\'s notice on another page the host switched to', async () => {
    const lateA = deferred<ReturnType<typeof answer>>();
    markSeenMock.mockImplementation((pageId: string) => (
      pageId === 'page-a' ? lateA.promise : Promise.resolve(answer(false, pageId))
    ));
    const view = render(<Shell>{host('page-a')}</Shell>);
    await pageShown();
    view.rerender(<Shell>{host('page-b')}</Shell>);
    await waitFor(() => expect(markSeenMock).toHaveBeenCalledWith('page-b'));
    await act(async () => { lateA.resolve(answer(true, 'page-a')); });
    expect(screen.queryByText(UPDATED)).not.toBeInTheDocument();

    view.rerender(<Shell>{host('page-a')}</Shell>);
    expect(await screen.findByText(UPDATED)).toBeInTheDocument();
  });

  it('says it once when development mode runs the effect twice', async () => {
    const first = deferred<ReturnType<typeof answer>>();
    markSeenMock.mockReturnValueOnce(first.promise).mockResolvedValueOnce(answer(false));
    render(<StrictMode><Shell>{host()}</Shell></StrictMode>);
    await pageShown();
    await waitFor(() => expect(markSeenMock).toHaveBeenCalledTimes(2));
    // The server told the first check; that run was cleaned up, the second is on screen.
    await act(async () => { first.resolve(answer(true)); });
    expect(await screen.findByText(UPDATED)).toBeInTheDocument();
    expect(screen.getAllByText(UPDATED)).toHaveLength(1);
  });
});
