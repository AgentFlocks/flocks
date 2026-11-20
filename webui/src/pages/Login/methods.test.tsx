import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import LoginPage, { PROBE_TIMEOUT_MS } from './index';

const { login, loginWith, methodLogin, available, otherAvailable, otherLogin, translation, registry, i18n, confirm } = vi.hoisted(() => {
  const methodLogin = vi.fn();
  const available = vi.fn();
  const otherAvailable = vi.fn();
  const otherLogin = vi.fn();
  return {
    i18n: { loadNamespaces: vi.fn(), hasLoadedNamespace: vi.fn() },
    confirm: vi.fn(),
    login: vi.fn(),
    loginWith: vi.fn(async (signIn: () => Promise<unknown>) => {
      await signIn();
    }),
    methodLogin,
    available,
    otherAvailable,
    otherLogin,
    translation: vi.fn(),
    registry: { loginMethods: [] as unknown[] },
  };
});

vi.mock('react-i18next', () => ({
  useTranslation: (ns: unknown, options: unknown) => {
    translation(ns, options);
    return { t: (key: string) => key, ready: true, i18n };
  },
}));
vi.mock('@/contexts/AuthContext', () => ({ useAuth: () => ({ login, loginWith }) }));
vi.mock('@/contexts/ProductNameContext', () => ({ useProductName: () => ({ productName: 'Flocks' }) }));
vi.mock('@/components/layout/AuthLayout', () => ({ default: ({ children }: { children: React.ReactNode }) => <>{children}</> }));
vi.mock('@ext/registry', () => ({ default: registry }));
vi.mock('@/components/common/ConfirmDialog', () => ({ requestConfirm: confirm }));

const directory = {
  id: 'directory',
  labelKey: 'directory.tab',
  usernameLabelKey: 'directory.username',
  usernamePlaceholderKey: 'directory.usernamePlaceholder',
  hintKey: 'directory.hint',
  available,
  login: methodLogin,
};

const tab = (name: string) => screen.getByRole('tab', { name });
const fillAndSubmit = (user: string, pass: string) => {
  fireEvent.change(screen.getByLabelText(/username|directory\.username/), { target: { value: user } });
  fireEvent.change(screen.getByPlaceholderText('fields.passwordPlaceholder'), { target: { value: pass } });
  fireEvent.click(screen.getByRole('button', { name: /actions\.login|actions\.loggingIn/ }));
};

describe('LoginPage with an extension login method', () => {
  beforeEach(() => {
    login.mockReset();
    loginWith.mockClear();
    methodLogin.mockReset();
    available.mockReset();
    otherAvailable.mockReset();
    otherLogin.mockReset();
    translation.mockClear();
    i18n.loadNamespaces.mockReset();
    i18n.loadNamespaces.mockResolvedValue(undefined);
    i18n.hasLoadedNamespace.mockReset();
    i18n.hasLoadedNamespace.mockReturnValue(true);
    registry.loginMethods = [directory];
    confirm.mockReset();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('offers no tabs while the method is not available', async () => {
    available.mockResolvedValue(false);
    render(<LoginPage />);
    expect(await screen.findByText('login.description')).toBeInTheDocument();
    expect(screen.queryByRole('tablist')).not.toBeInTheDocument();
  });

  it('treats a method that throws or rejects as unavailable, without breaking the page', async () => {
    available.mockImplementation(() => {
      throw new Error('boom');
    });
    registry.loginMethods = [directory, { ...directory, id: 'other', labelKey: 'other.tab', available: otherAvailable, login: otherLogin }];
    otherAvailable.mockRejectedValue(new Error('offline'));
    render(<LoginPage />);
    expect(await screen.findByText('login.description')).toBeInTheDocument();
    expect(screen.queryByRole('tablist')).not.toBeInTheDocument();
  });

  it('draws once: a method that does not answer in time is dropped, the others are shown', async () => {
    vi.useFakeTimers();
    available.mockResolvedValue(true);
    otherAvailable.mockReturnValue(new Promise(() => {}));
    registry.loginMethods = [directory, { ...directory, id: 'other', labelKey: 'other.tab', available: otherAvailable, login: otherLogin }];
    render(<LoginPage />);
    expect(screen.getByRole('status')).toBeInTheDocument();
    expect(screen.queryByRole('tablist')).not.toBeInTheDocument();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(PROBE_TIMEOUT_MS);
    });
    expect(screen.getAllByRole('tab').map((node) => node.textContent)).toEqual(['login.methodLocal', 'directory.tab']);
  });

  it('waits for auth alone, and loads each method namespace with its check', async () => {
    available.mockResolvedValue(true);
    registry.loginMethods = [{ ...directory, ns: 'vendor' }];
    render(<LoginPage />);
    await screen.findByRole('tablist');
    expect(translation).toHaveBeenCalledWith('auth', { useSuspense: false });
    expect(i18n.loadNamespaces).toHaveBeenCalledWith('vendor');
  });

  it('drops a method whose namespace hangs or throws, and offers to check again', async () => {
    vi.useFakeTimers();
    available.mockResolvedValue(true);
    otherAvailable.mockResolvedValue(true);
    i18n.loadNamespaces.mockImplementation((ns: string) => {
      if (ns === 'hangs') return new Promise(() => {});
      throw new Error('loader exploded');
    });
    registry.loginMethods = [
      { ...directory, ns: 'hangs' },
      { ...directory, id: 'other', labelKey: 'other.tab', ns: 'throws', available: otherAvailable, login: otherLogin },
    ];
    render(<LoginPage />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(PROBE_TIMEOUT_MS);
    });
    // The local account's form, without the tabs that could not load.
    expect(screen.getByText('login.description')).toBeInTheDocument();
    expect(screen.queryByRole('tablist')).not.toBeInTheDocument();
    const again = screen.getByRole('button', { name: 'login.methodsRetry' });

    // Loaded on a second try: the tab appears.
    i18n.loadNamespaces.mockResolvedValue(undefined);
    fireEvent.click(again);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(screen.getAllByRole('tab').map((node) => node.textContent)).toEqual(['login.methodLocal', 'directory.tab', 'other.tab']);
    expect(screen.queryByRole('button', { name: 'login.methodsRetry' })).not.toBeInTheDocument();
  });

  it('keeps the first registration of an id, whatever the orders', async () => {
    available.mockResolvedValue(true);
    otherAvailable.mockResolvedValue(true);
    registry.loginMethods = [
      { ...directory, order: 10 },
      { ...directory, labelKey: 'later.tab', order: 1, available: otherAvailable, login: otherLogin },
    ];
    render(<LoginPage />);
    await screen.findByRole('tablist');
    expect(screen.getAllByRole('tab').map((node) => node.textContent)).toEqual(['login.methodLocal', 'directory.tab']);
  });

  it('signs in with the selected method, its labels and hint in place of the local ones', async () => {
    available.mockResolvedValue(true);
    methodLogin.mockResolvedValue({ id: 'usr_1', username: 'alice', role: 'member', status: 'active', must_reset_password: false });
    render(<LoginPage />);
    expect(await screen.findByRole('tablist', { name: 'login.methods' })).toBeInTheDocument();
    expect(tab('login.methodLocal')).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByText('flocks admin list-users')).toBeInTheDocument();

    fireEvent.click(tab('directory.tab'));
    expect(tab('directory.tab')).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByLabelText('directory.username')).toHaveAttribute('placeholder', 'directory.usernamePlaceholder');
    expect(screen.getByText('directory.hint')).toBeInTheDocument();
    expect(screen.queryByText('flocks admin list-users')).not.toBeInTheDocument();

    fillAndSubmit(' alice ', 'secret');
    await waitFor(() => expect(methodLogin).toHaveBeenCalledWith('alice', 'secret'));
    expect(loginWith).toHaveBeenCalledTimes(1);
    expect(login).not.toHaveBeenCalled();
  });

  it('keeps the tabs still while a sign-in is under way', async () => {
    available.mockResolvedValue(true);
    let settle: (value: unknown) => void = () => {};
    methodLogin.mockReturnValue(new Promise((resolve, reject) => {
      settle = (value) => (value instanceof Error ? reject(value) : resolve(value));
    }));
    render(<LoginPage />);
    fireEvent.click(await screen.findByRole('tab', { name: 'directory.tab' }));
    fillAndSubmit('alice', 'secret');
    await waitFor(() => expect(methodLogin).toHaveBeenCalled());

    fireEvent.click(tab('login.methodLocal'));
    expect(tab('directory.tab')).toHaveAttribute('aria-selected', 'true');
    fireEvent.keyDown(tab('directory.tab'), { key: 'ArrowLeft' });
    expect(tab('directory.tab')).toHaveAttribute('aria-selected', 'true');
    fireEvent.keyDown(tab('directory.tab'), { key: 'ArrowRight' });
    expect(tab('directory.tab')).toHaveAttribute('aria-selected', 'true');
    expect(tab('login.methodLocal')).toHaveAttribute('aria-disabled', 'true');

    await act(async () => settle(Object.assign(new Error('x'), { response: { data: { message: 'LDAP 账号或密码错误，请重试。' } } })));
    expect(await screen.findByText('LDAP 账号或密码错误，请重试。')).toBeInTheDocument();
    expect(screen.getByLabelText('directory.username')).toBeInTheDocument();
    fireEvent.click(tab('login.methodLocal'));
    expect(tab('login.methodLocal')).toHaveAttribute('aria-selected', 'true');
  });

  it('keeps an extension called "local" and repeated ids apart from the local account', async () => {
    available.mockResolvedValue(true);
    otherAvailable.mockResolvedValue(true);
    registry.loginMethods = [
      { ...directory, id: 'local', labelKey: 'impostor.tab' },
      { ...directory, id: 'local', labelKey: 'repeat.tab', available: otherAvailable, login: otherLogin },
    ];
    render(<LoginPage />);
    await screen.findByRole('tablist');
    expect(screen.getAllByRole('tab').map((node) => node.textContent)).toEqual(['login.methodLocal', 'impostor.tab']);
    expect(screen.getAllByRole('tab', { selected: true })).toHaveLength(1);
    login.mockResolvedValue(undefined);
    fillAndSubmit('admin', 'secret');
    await waitFor(() => expect(login).toHaveBeenCalledWith('admin', 'secret'));
    expect(methodLogin).not.toHaveBeenCalled();
  });

  it('clears only when the method changes, and shows a password hidden again in the next tab', async () => {
    available.mockResolvedValue(true);
    render(<LoginPage />);
    await screen.findByRole('tablist');
    const passwordField = () => screen.getByPlaceholderText('fields.passwordPlaceholder');
    fireEvent.change(passwordField(), { target: { value: 'typed' } });
    fireEvent.click(tab('login.methodLocal'));
    expect(passwordField()).toHaveValue('typed');

    fireEvent.click(screen.getByRole('button', { name: 'fields.showPassword' }));
    expect(passwordField()).toHaveAttribute('type', 'text');
    fireEvent.click(tab('directory.tab'));
    expect(passwordField()).toHaveValue('');
    expect(passwordField()).toHaveAttribute('type', 'password');
  });

  it('asks before ending the oldest session, and signs in again when the person agrees', async () => {
    available.mockResolvedValue(false);
    const atLimit = Object.assign(new Error('409'), {
      response: { status: 409, data: { error: 'HTTPException', message: { code: 'session_limit', message: '已达上限' } } },
    });
    login.mockRejectedValueOnce(atLimit).mockResolvedValueOnce(undefined);
    confirm.mockResolvedValue(true);
    render(<LoginPage />);
    await screen.findByText('login.description');
    fillAndSubmit('mia', 'secret');
    await waitFor(() => expect(login).toHaveBeenCalledTimes(2));
    expect(confirm).toHaveBeenCalledWith(
      expect.objectContaining({ title: 'login.sessionLimitTitle', confirmText: 'login.sessionLimitConfirm' }),
      expect.any(AbortSignal),
    );
    expect(login.mock.calls[0]).toEqual(['mia', 'secret']);
    expect(login.mock.calls[1]).toEqual(['mia', 'secret', { replaceOldestSession: true, sessionsToEnd: 1 }]);
  });

  it('creates no session when the person cancels, for an extension method too', async () => {
    available.mockResolvedValue(true);
    methodLogin.mockRejectedValue(Object.assign(new Error('409'), {
      response: { status: 409, data: { message: { code: 'session_limit', message: '已达上限' } } },
    }));
    confirm.mockResolvedValue(false);
    render(<LoginPage />);
    fireEvent.click(await screen.findByRole('tab', { name: 'directory.tab' }));
    fillAndSubmit('alice', 'secret');
    expect(await screen.findByText('login.sessionLimitCancelled')).toBeInTheDocument();
    expect(methodLogin).toHaveBeenCalledTimes(1);
    expect(methodLogin).toHaveBeenCalledWith('alice', 'secret');
  });

  it('asks about the account and method that were sent, and the second try repeats them', async () => {
    available.mockResolvedValue(true);
    const atLimit = Object.assign(new Error('409'), {
      response: { status: 409, data: { message: { code: 'session_limit', message: '已达上限' } } },
    });
    methodLogin.mockRejectedValueOnce(atLimit).mockResolvedValueOnce({ id: 'usr_1', username: 'alice' });
    let answer: (value: boolean) => void = () => {};
    confirm.mockReturnValue(new Promise<boolean>((resolve) => { answer = resolve; }));
    render(<LoginPage />);
    fireEvent.click(await screen.findByRole('tab', { name: 'directory.tab' }));
    fillAndSubmit('alice', 'secret');
    await waitFor(() => expect(confirm).toHaveBeenCalled());
    // The form is locked while the sign-in is under way.
    expect(screen.getByLabelText('directory.username')).toHaveAttribute('readonly');
    expect(screen.getByPlaceholderText('fields.passwordPlaceholder')).toHaveAttribute('readonly');
    // Whatever the form says now, the second try is the one asked about.
    fireEvent.change(screen.getByLabelText('directory.username'), { target: { value: 'bob' } });
    await act(async () => answer(true));
    await waitFor(() => expect(methodLogin).toHaveBeenCalledTimes(2));
    expect(methodLogin.mock.calls[1]).toEqual(['alice', 'secret', { replaceOldestSession: true, sessionsToEnd: 1 }]);
  });

  it('does nothing with an answer that comes after the page is gone', async () => {
    available.mockResolvedValue(false);
    login.mockRejectedValue(Object.assign(new Error('409'), {
      response: { status: 409, data: { message: { code: 'session_limit', message: '已达上限' } } },
    }));
    let answer: (value: boolean) => void = () => {};
    confirm.mockReturnValue(new Promise<boolean>((resolve) => { answer = resolve; }));
    const { unmount } = render(<LoginPage />);
    await screen.findByText('login.description');
    fillAndSubmit('mia', 'secret');
    await waitFor(() => expect(confirm).toHaveBeenCalled());
    unmount();
    await act(async () => answer(true));
    expect(login).toHaveBeenCalledTimes(1);
  });

  it('asks again, with the new number, when more sessions would end by the time the person agrees', async () => {
    available.mockResolvedValue(false);
    const limit = (count: number) => Object.assign(new Error('409'), {
      response: { status: 409, data: { message: { code: 'session_limit', message: '已达上限', sessions_to_end: count } } },
    });
    login.mockRejectedValueOnce(limit(1)).mockRejectedValueOnce(limit(3)).mockResolvedValueOnce(undefined);
    confirm.mockResolvedValue(true);
    render(<LoginPage />);
    await screen.findByText('login.description');
    fillAndSubmit('mia', 'secret');
    await waitFor(() => expect(login).toHaveBeenCalledTimes(3));
    expect(confirm).toHaveBeenCalledTimes(2);
    expect(confirm.mock.calls[1][0]).toEqual(expect.objectContaining({ confirmText: 'login.sessionLimitConfirmMany' }));
    // Each try carries what the person agreed to then: one, then three.
    expect(login.mock.calls[1]).toEqual(['mia', 'secret', { replaceOldestSession: true, sessionsToEnd: 1 }]);
    expect(login.mock.calls[2]).toEqual(['mia', 'secret', { replaceOldestSession: true, sessionsToEnd: 3 }]);
  });

  it('says how many sessions end when the limit was lowered under them', async () => {
    available.mockResolvedValue(false);
    login.mockRejectedValueOnce(Object.assign(new Error('409'), {
      response: { status: 409, data: { message: { code: 'session_limit', message: '已达上限', sessions_to_end: 3 } } },
    })).mockResolvedValueOnce(undefined);
    confirm.mockResolvedValue(true);
    render(<LoginPage />);
    await screen.findByText('login.description');
    fillAndSubmit('mia', 'secret');
    await waitFor(() => expect(login).toHaveBeenCalledTimes(2));
    expect(confirm).toHaveBeenCalledWith(
      expect.objectContaining({ description: 'login.sessionLimitDescriptionMany', confirmText: 'login.sessionLimitConfirmMany' }),
      expect.any(AbortSignal),
    );
  });
});
