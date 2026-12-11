import { StrictMode } from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import LoginPage, { PROBE_TIMEOUT_MS } from './index';

// A sign-in on another site: a button under the form, and the page's answer to
// how it came back (refused, or at the account's session limit).
const { loginWith, registry, confirm, i18n, available, resume, redirectUrl } = vi.hoisted(() => ({
  loginWith: vi.fn(async (signIn: () => Promise<unknown>) => {
    await signIn();
  }),
  registry: { loginMethods: [] as unknown[] },
  confirm: vi.fn(),
  i18n: { loadNamespaces: vi.fn(async () => undefined), hasLoadedNamespace: vi.fn(() => true) },
  available: vi.fn(),
  resume: vi.fn(),
  redirectUrl: vi.fn((returnTo: string) => `/api/vendor/start?returnTo=${encodeURIComponent(returnTo)}`),
}));

// The vendor's words it has: any other key falls back to the default given.
const VENDOR_WORDS = new Set(['vendor.errors.not_member']);

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, options?: Record<string, unknown>) => {
      if (options?.defaultValue !== undefined && !VENDOR_WORDS.has(key)) return options.defaultValue;
      return [key, options?.method !== undefined && `method=${options.method}`, options?.count !== undefined && `count=${options.count}`]
        .filter(Boolean)
        .join(' ');
    },
    ready: true,
    i18n,
  }),
}));
vi.mock('@/contexts/AuthContext', () => ({ useAuth: () => ({ login: vi.fn(), loginWith }) }));
vi.mock('@/contexts/ProductNameContext', () => ({ useProductName: () => ({ productName: 'Flocks' }) }));
vi.mock('@/components/layout/AuthLayout', () => ({ default: ({ children }: { children: React.ReactNode }) => <>{children}</> }));
vi.mock('@ext/registry', () => ({ default: registry }));
vi.mock('@/components/common/ConfirmDialog', () => ({ requestConfirm: confirm }));

const elsewhere = {
  id: 'vendor',
  kind: 'redirect' as const,
  labelKey: 'vendor.button',
  nameKey: 'vendor.name',
  ns: 'vendor',
  errorKeyPrefix: 'vendor.errors.',
  available,
  redirectUrl,
  resume,
};

const realLocation = window.location;

/** The page opened at `address` (the backend's redirect back, or a plain visit). */
const openAt = (address: string) => window.history.replaceState(null, '', address);

const refusal = (status: number, data: unknown) => Object.assign(new Error(String(status)), { response: { status, data } });

describe('LoginPage with a sign-in on another site', () => {
  beforeEach(() => {
    registry.loginMethods = [elsewhere];
    available.mockReset();
    available.mockResolvedValue(true);
    resume.mockReset();
    redirectUrl.mockClear();
    loginWith.mockClear();
    confirm.mockReset();
    openAt('/login');
  });

  afterEach(() => {
    vi.useRealTimers();
    Object.defineProperty(window, 'location', { configurable: true, value: realLocation });
    openAt('/');
  });

  /** The page as the browser is leaving it for the other site's sign-in. */
  const leaveFor = () => {
    Object.defineProperty(window, 'location', {
      configurable: true,
      value: { ...realLocation, pathname: '/login', search: '', hash: '', assign: vi.fn() },
    });
  };
  const directory = {
    id: 'directory',
    labelKey: 'directory.tab',
    available: vi.fn(async () => true),
    login: vi.fn(),
  };

  it('offers it as a button under the form, which goes to its sign-in with the page to come back to', async () => {
    const assign = vi.fn();
    Object.defineProperty(window, 'location', {
      configurable: true,
      value: { ...realLocation, pathname: '/login', search: '?returnTo=%2Fsessions%2F1', hash: '', assign },
    });
    render(<LoginPage />);
    const button = await screen.findByRole('button', { name: 'vendor.button' });
    expect(screen.queryByRole('tablist')).not.toBeInTheDocument();
    expect(screen.getByText('login.descriptionMethods')).toBeInTheDocument();

    fireEvent.click(button);
    expect(redirectUrl).toHaveBeenCalledWith('/sessions/1');
    expect(assign).toHaveBeenCalledWith('/api/vendor/start?returnTo=%2Fsessions%2F1');
    expect(button).toBeDisabled();
    expect(button).toHaveTextContent('login.redirecting');
    expect(screen.getByRole('button', { name: 'actions.login' })).toBeDisabled();

    // Back from the other site's page with this one kept as it was: usable again.
    act(() => {
      window.dispatchEvent(Object.assign(new Event('pageshow'), { persisted: true }));
    });
    expect(screen.getByRole('button', { name: 'vendor.button' })).not.toBeDisabled();
  });

  it('does not pass on a page to come back to that would leave the site', async () => {
    const assign = vi.fn();
    Object.defineProperty(window, 'location', {
      configurable: true,
      value: { ...realLocation, pathname: '/login', search: '?returnTo=%2F%2Fevil.example', hash: '', assign },
    });
    render(<LoginPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'vendor.button' }));
    expect(redirectUrl).toHaveBeenCalledWith('/');
  });

  it('offers no button while the method is not available', async () => {
    available.mockResolvedValue(false);
    render(<LoginPage />);
    expect(await screen.findByText('login.description')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'vendor.button' })).not.toBeInTheDocument();
  });

  it('says why it came back refused, in the method’s words, and cleans the address', async () => {
    openAt('/login?login_method=vendor&login_error=not_member&returnTo=%2Fx');
    render(<LoginPage />);
    expect(await screen.findByText('vendor.errors.not_member method=vendor.name')).toBeInTheDocument();
    expect(window.location.search).toBe('?returnTo=%2Fx');
  });

  it('uses the general words for a code it has none for, and for an odd one', async () => {
    openAt('/login?login_method=vendor&login_error=no_such_code');
    const { unmount } = render(<LoginPage />);
    expect(await screen.findByText('login.redirectFailed method=vendor.name')).toBeInTheDocument();
    unmount();

    openAt('/login?login_method=vendor&login_error=%3Cscript%3E');
    render(<LoginPage />);
    expect(await screen.findByText('login.redirectFailed method=vendor.name')).toBeInTheDocument();
  });

  it('uses plain words when the method is no longer offered, and says nothing for one it does not have', async () => {
    available.mockResolvedValue(false);
    openAt('/login?login_method=vendor&login_error=config');
    const { unmount } = render(<LoginPage />);
    expect(await screen.findByText('login.redirectFailedPlain')).toBeInTheDocument();
    unmount();

    openAt('/login?login_method=someone_else&login_error=config');
    render(<LoginPage />);
    expect(await screen.findByText('login.description')).toBeInTheDocument();
    expect(screen.queryByText(/redirectFailed/)).not.toBeInTheDocument();
    expect(window.location.search).toBe('');
  });

  it('asks at the session limit and goes on with the answer, asking again when more must end', async () => {
    openAt('/login?login_method=vendor&login_pending=session_limit&sessions_to_end=2');
    confirm.mockResolvedValue(true);
    resume
      .mockRejectedValueOnce(refusal(409, { detail: { code: 'session_limit', message: '已达上限', sessions_to_end: 3 } }))
      .mockResolvedValueOnce({ id: 'usr_1', username: '张三 (vendor)' });
    render(<LoginPage />);
    await waitFor(() => expect(loginWith).toHaveBeenCalledTimes(2));
    expect(confirm).toHaveBeenCalledTimes(2);
    expect(confirm.mock.calls[0][0]).toMatchObject({
      title: 'login.sessionLimitTitle',
      description: 'login.sessionLimitRedirectMany method=vendor.name count=2',
      confirmText: 'login.sessionLimitConfirmMany count=2',
    });
    expect(confirm.mock.calls[1][0].description).toBe('login.sessionLimitRedirectMany method=vendor.name count=3');
    expect(resume.mock.calls).toEqual([
      [{ replaceOldestSession: true, sessionsToEnd: 2 }],
      [{ replaceOldestSession: true, sessionsToEnd: 3 }],
    ]);
    expect(window.location.search).toBe('');
  });

  it('says no session was made when the person declines, and the form works again', async () => {
    openAt('/login?login_method=vendor&login_pending=session_limit&sessions_to_end=1');
    confirm.mockResolvedValue(false);
    render(<LoginPage />);
    expect(await screen.findByText('login.sessionLimitCancelled')).toBeInTheDocument();
    expect(confirm.mock.calls[0][0].description).toBe('login.sessionLimitRedirect method=vendor.name count=1');
    expect(resume).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'actions.login' })).not.toBeDisabled();
  });

  it('shows why going on was refused', async () => {
    openAt('/login?login_method=vendor&login_pending=session_limit');
    confirm.mockResolvedValue(true);
    resume.mockRejectedValue(refusal(400, { detail: '确认已过期，请重新扫码' }));
    render(<LoginPage />);
    expect(await screen.findByText('确认已过期，请重新扫码')).toBeInTheDocument();
    expect(resume).toHaveBeenCalledWith({ replaceOldestSession: true, sessionsToEnd: 1 });
  });

  it('cannot go on without a way to: says so instead of asking', async () => {
    registry.loginMethods = [{ ...elsewhere, resume: undefined }];
    openAt('/login?login_method=vendor&login_pending=session_limit');
    render(<LoginPage />);
    expect(await screen.findByText('login.redirectFailed method=vendor.name')).toBeInTheDocument();
    expect(confirm).not.toHaveBeenCalled();
  });

  it('asks once under StrictMode, and goes on once', async () => {
    openAt('/login?login_method=vendor&login_pending=session_limit');
    const answered: number[] = [];
    confirm.mockImplementation((_options: unknown, signal?: AbortSignal) => new Promise((resolve) => {
      if (signal?.aborted) return resolve(false);
      const timer = setTimeout(() => {
        answered.push(confirm.mock.calls.length);
        resolve(true);
      }, 10);
      signal?.addEventListener('abort', () => {
        clearTimeout(timer);
        resolve(false);
      });
    }));
    resume.mockResolvedValue({ id: 'usr_1', username: 'x' });
    render(<StrictMode><LoginPage /></StrictMode>);
    await waitFor(() => expect(loginWith).toHaveBeenCalledTimes(1));
    expect(resume).toHaveBeenCalledTimes(1);
    // One question on the screen, answered once (a question withdrawn with a mount would answer false).
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(answered).toHaveLength(1);
    expect(screen.queryByText('login.sessionLimitCancelled')).not.toBeInTheDocument();
  });

  it('keeps the way of signing in as it is while the page leaves for the other site', async () => {
    registry.loginMethods = [directory, elsewhere];
    leaveFor();
    render(<LoginPage />);
    const button = await screen.findByRole('button', { name: 'vendor.button' });
    const local = screen.getByRole('tab', { name: 'login.methodLocal' });
    expect(screen.getByRole('tab', { name: 'directory.tab' })).not.toHaveAttribute('aria-disabled');
    fireEvent.click(button);
    expect(screen.getByRole('tab', { name: 'directory.tab' })).toHaveAttribute('aria-disabled', 'true');
    fireEvent.click(screen.getByRole('tab', { name: 'directory.tab' }));
    expect(local).toHaveAttribute('aria-selected', 'true');
    fireEvent.keyDown(local, { key: 'ArrowRight' });
    expect(local).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('tab', { name: 'directory.tab' })).toHaveAttribute('aria-selected', 'false');
  });

  it('does not check the ways of signing in again while the page leaves', async () => {
    vi.useFakeTimers();
    registry.loginMethods = [{ ...directory, available: vi.fn(() => new Promise<boolean>(() => {})) }, elsewhere];
    leaveFor();
    render(<LoginPage />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(PROBE_TIMEOUT_MS);
    });
    const retry = screen.getByRole('button', { name: 'login.methodsRetry' });
    expect(retry).not.toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'vendor.button' }));
    expect(retry).toBeDisabled();
  });

  it('ignores a method that cannot sign in', async () => {
    registry.loginMethods = [{ ...elsewhere, redirectUrl: undefined }];
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    render(<LoginPage />);
    expect(await screen.findByText('login.description')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'vendor.button' })).not.toBeInTheDocument();
    warn.mockRestore();
  });
});
