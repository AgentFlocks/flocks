// Regression (PLT-0892): the success notice must be visible before the auth refresh
// replaces this page; previously setSuccess ran after refresh() had unmounted it.
import { StrictMode } from 'react';
import { act, render, screen, fireEvent, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import ForceChangePasswordPage from './index';

const refresh = vi.fn(() => Promise.resolve());
const changePassword = vi.fn(() => Promise.resolve());
const passwordRules = vi.fn((_options?: { signal?: AbortSignal }) => Promise.resolve({
  min_length: 8, require_lower: false, require_digit: false, require_upper: false, require_special: false,
}));
const logout = vi.fn();
let signedIn: Record<string, unknown> = { username: 'tmp' };

vi.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({ user: signedIn, refresh, logout }),
}));
vi.mock('@/api/auth', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/auth')>();
  return {
    ...actual,
    authApi: {
      changePassword: (...args: unknown[]) => changePassword(...args),
      passwordRules: (options?: { signal?: AbortSignal }) => passwordRules(options),
    },
  };
});
vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (k: string, o?: Record<string, unknown>) => (o ? `${k}:${JSON.stringify(o)}` : k) }),
}));
vi.mock('@/components/layout/AuthLayout', () => ({ default: ({ children }: { children: React.ReactNode }) => <div>{children}</div> }));
vi.mock('@/components/common/PasswordInput', () => ({
  default: (props: any) => <input {...props} type="password" />,
}));

describe('ForceChangePasswordPage', () => {
  it('shows the success notice before refreshing auth', async () => {
    render(<ForceChangePasswordPage />);
    // Submitting waits for the rules' first answer.
    await waitFor(() => expect(screen.getByRole('button', { name: 'forceChange.submitButton' })).not.toBeDisabled());
    const inputs = document.querySelectorAll('input[type=password]');
    fireEvent.change(inputs[0], { target: { value: 'old-pass-1' } });
    fireEvent.change(inputs[1], { target: { value: 'Fresh!Pass1' } });
    fireEvent.change(inputs[2], { target: { value: 'Fresh!Pass1' } });
    fireEvent.submit(document.querySelector('form')!);
    await waitFor(() => expect(changePassword).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.getByText('forceChange.success')).toBeTruthy());
    // refresh happens only after the notice was rendered
    expect(refresh).not.toHaveBeenCalled();
    await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1), { timeout: 3000 });
  });

  it('says why the password must change, and the policy\'s rules, and checks them before sending', async () => {
    signedIn = { username: 'mia', password_change_reason: 'first_login' }; // secret-guard: allow 误报：改密原因代码，不是口令
    passwordRules.mockResolvedValue({
      min_length: 10, require_lower: true, require_digit: true, require_upper: true, require_special: false,
    });
    changePassword.mockClear();
    render(<ForceChangePasswordPage />);
    expect(screen.getByText('forceChange.firstLoginTitle')).toBeTruthy();
    expect(screen.getByText('forceChange.policyDescription')).toBeTruthy();
    await waitFor(() => expect(document.getElementById('force-change-rules')?.textContent).toContain('"count":10'));
    await waitFor(() => expect(screen.getByRole('button', { name: 'forceChange.submitButton' })).not.toBeDisabled());
    expect(document.getElementById('force-change-rules')?.textContent).toContain('forceChange.rulesInclude');
    const inputs = document.querySelectorAll('input[type=password]');
    fireEvent.change(inputs[0], { target: { value: 'given-pass-1' } });
    fireEvent.change(inputs[1], { target: { value: 'lowercase-12' } });
    fireEvent.change(inputs[2], { target: { value: 'lowercase-12' } });
    fireEvent.submit(document.querySelector('form')!);
    // Lacks an uppercase letter: said here, nothing sent.
    expect(await screen.findByText(/forceChange\.missing/)).toBeTruthy();
    expect(changePassword).not.toHaveBeenCalled();
    signedIn = { username: 'tmp' };
    passwordRules.mockResolvedValue({
      min_length: 8, require_lower: false, require_digit: false, require_upper: false, require_special: false,
    });
  });

  it('checks the rules as they are when sent, not as they were when the page opened', async () => {
    changePassword.mockClear();
    // Opened under a rule asking for an uppercase letter; the administrator dropped it since.
    passwordRules.mockResolvedValueOnce({
      min_length: 8, require_lower: true, require_digit: true, require_upper: true, require_special: false,
    }).mockResolvedValueOnce({
      min_length: 8, require_lower: true, require_digit: true, require_upper: false, require_special: false,
    });
    render(<ForceChangePasswordPage />);
    await waitFor(() => expect(screen.getByRole('button', { name: 'forceChange.submitButton' })).not.toBeDisabled());
    const inputs = document.querySelectorAll('input[type=password]');
    fireEvent.change(inputs[0], { target: { value: 'old-pass-1' } });
    fireEvent.change(inputs[1], { target: { value: 'lowercase-12' } });
    fireEvent.change(inputs[2], { target: { value: 'lowercase-12' } });
    fireEvent.submit(document.querySelector('form')!);
    await waitFor(() => expect(changePassword).toHaveBeenCalledTimes(1));
    expect(screen.queryByText(/forceChange\.missing/)).toBeNull();
    // No native length limit stands before the page's own words.
    expect(inputs[1]).not.toHaveAttribute('minlength');
    expect(inputs[2]).not.toHaveAttribute('minlength');
  });

  it('names an expired password as such', () => {
    signedIn = { username: 'mia', password_change_reason: 'expired' }; // secret-guard: allow 误报：改密原因代码，不是口令
    render(<ForceChangePasswordPage />);
    expect(screen.getByText('forceChange.expiredTitle')).toBeTruthy();
    signedIn = { username: 'tmp' };
  });

  const FREE = { min_length: 8, require_lower: false, require_digit: false, require_upper: false, require_special: false };
  const untilWithdrawn = (options?: { signal?: AbortSignal }) => new Promise<never>((_resolve, reject) => {
    options?.signal?.addEventListener('abort', () => reject(new Error('canceled')));
  });

  it('sends nothing once the page is left while it checks the rules', async () => {
    changePassword.mockClear();
    passwordRules.mockResolvedValueOnce(FREE).mockImplementationOnce(untilWithdrawn);
    render(<ForceChangePasswordPage />);
    await waitFor(() => expect(screen.getByRole('button', { name: 'forceChange.submitButton' })).not.toBeDisabled());
    const inputs = document.querySelectorAll('input[type=password]');
    fireEvent.change(inputs[0], { target: { value: 'old-pass-1' } });
    fireEvent.change(inputs[1], { target: { value: 'Fresh!Pass1' } });
    fireEvent.change(inputs[2], { target: { value: 'Fresh!Pass1' } });
    fireEvent.submit(document.querySelector('form')!);
    // Signed out while the rules are being asked again.
    await act(async () => { fireEvent.click(screen.getByText('actions.logout')); });
    expect(logout).toHaveBeenCalled();
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 20)); });
    expect(changePassword).not.toHaveBeenCalled();
    passwordRules.mockResolvedValue(FREE);
  });

  it('keeps the length every new password needs when the rules cannot be read', async () => {
    changePassword.mockClear();
    passwordRules.mockResolvedValueOnce(FREE).mockRejectedValueOnce(new Error('network'));
    render(<ForceChangePasswordPage />);
    await waitFor(() => expect(screen.getByRole('button', { name: 'forceChange.submitButton' })).not.toBeDisabled());
    const inputs = document.querySelectorAll('input[type=password]');
    fireEvent.change(inputs[0], { target: { value: 'old-pass-1' } });
    fireEvent.change(inputs[1], { target: { value: 'Short1!' } });
    fireEvent.change(inputs[2], { target: { value: 'Short1!' } });
    fireEvent.submit(document.querySelector('form')!);
    expect(await screen.findByText(/forceChange\.tooShort.*"count":8/)).toBeTruthy();
    expect(changePassword).not.toHaveBeenCalled();
    passwordRules.mockResolvedValue(FREE);
  });

  it('opens the form with the question still standing, not one StrictMode withdrew', async () => {
    let answer: (value: typeof FREE) => void = () => {};
    passwordRules.mockImplementationOnce(untilWithdrawn)
      .mockImplementationOnce(() => new Promise((resolve) => { answer = resolve; }));
    render(<StrictMode><ForceChangePasswordPage /></StrictMode>);
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 20)); });
    // The first question was withdrawn; the second has not answered: still closed.
    expect(screen.getByRole('button', { name: 'forceChange.submitButton' })).toBeDisabled();
    await act(async () => answer(FREE));
    await waitFor(() => expect(screen.getByRole('button', { name: 'forceChange.submitButton' })).not.toBeDisabled());
    passwordRules.mockResolvedValue(FREE);
  });

  it('stays locked while signing out, and comes back as it was when that fails', async () => {
    changePassword.mockClear();
    let failSignOut: (reason: unknown) => void = () => {};
    logout.mockImplementationOnce(() => new Promise((_resolve, reject) => { failSignOut = reject; }));
    // The first rules question is still under way when the person signs out.
    passwordRules.mockImplementationOnce(untilWithdrawn).mockResolvedValueOnce(FREE);
    render(<ForceChangePasswordPage />);
    const submit = screen.getByRole('button', { name: 'forceChange.submitButton' });
    await act(async () => { fireEvent.click(screen.getByText('actions.logout')); });
    expect(submit).toBeDisabled();
    expect(screen.getByText('actions.logout').closest('button')).toBeDisabled();
    await act(async () => failSignOut(new Error('503')));
    expect(await screen.findByText('forceChange.logoutFailed')).toBeTruthy();
    // The rules cut off are asked again; the form opens.
    await waitFor(() => expect(submit).not.toBeDisabled());
    passwordRules.mockResolvedValue(FREE);
  });

  it('does not refresh who is signed in once the page was left after a change', async () => {
    refresh.mockClear();
    changePassword.mockImplementationOnce(() => Promise.resolve());
    logout.mockImplementationOnce(() => Promise.resolve());
    render(<ForceChangePasswordPage />);
    await waitFor(() => expect(screen.getByRole('button', { name: 'forceChange.submitButton' })).not.toBeDisabled());
    const inputs = document.querySelectorAll('input[type=password]');
    fireEvent.change(inputs[0], { target: { value: 'old-pass-1' } });
    fireEvent.change(inputs[1], { target: { value: 'Fresh!Pass1' } });
    fireEvent.change(inputs[2], { target: { value: 'Fresh!Pass1' } });
    fireEvent.submit(document.querySelector('form')!);
    await screen.findByText('forceChange.success');
    // Signed out during the moment the notice shows.
    await act(async () => { fireEvent.click(screen.getByText('actions.logout')); });
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 1000)); });
    expect(refresh).not.toHaveBeenCalled();
  });

  it('reads who is signed in after a change even when the sign-out started meanwhile fails', async () => {
    refresh.mockClear();
    let failSignOut: (reason: unknown) => void = () => {};
    changePassword.mockImplementationOnce(() => Promise.resolve());
    logout.mockImplementationOnce(() => new Promise((_resolve, reject) => { failSignOut = reject; }));
    render(<ForceChangePasswordPage />);
    await waitFor(() => expect(screen.getByRole('button', { name: 'forceChange.submitButton' })).not.toBeDisabled());
    const inputs = document.querySelectorAll('input[type=password]');
    fireEvent.change(inputs[0], { target: { value: 'old-pass-1' } });
    fireEvent.change(inputs[1], { target: { value: 'Fresh!Pass1' } });
    fireEvent.change(inputs[2], { target: { value: 'Fresh!Pass1' } });
    fireEvent.submit(document.querySelector('form')!);
    await screen.findByText('forceChange.success');
    await act(async () => { fireEvent.click(screen.getByText('actions.logout')); });
    await act(async () => failSignOut(new Error('503')));
    // The change stands: the session is read again (and the page moves on), not left on the form.
    await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
    expect(screen.queryByText('forceChange.logoutFailed')).toBeNull();
  });
});
