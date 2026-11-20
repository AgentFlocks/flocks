import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import LoginPage, { PROBE_TIMEOUT_MS } from './index';

const { login, loginWith, methodLogin, available, otherAvailable, otherLogin, translation, registry, i18n } = vi.hoisted(() => {
  const methodLogin = vi.fn();
  const available = vi.fn();
  const otherAvailable = vi.fn();
  const otherLogin = vi.fn();
  return {
    i18n: { loadNamespaces: vi.fn(), hasLoadedNamespace: vi.fn() },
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
});
