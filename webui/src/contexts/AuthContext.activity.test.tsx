import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ACTIVITY_EVERY_MS, AuthProvider, useAuth } from './AuthContext';

const api = vi.hoisted(() => ({
  bootstrapStatus: vi.fn(),
  me: vi.fn(),
  recordActivity: vi.fn(),
  logout: vi.fn(),
}));

vi.mock('@/api/auth', () => ({ authApi: api }));
vi.mock('@/i18n', () => ({ default: { changeLanguage: vi.fn(), language: 'zh-CN' } }));

function Who() {
  const { user, logout } = useAuth();
  return (
    <>
      <p>{user ? `in:${user.username}:${user.role}` : 'out'}</p>
      <button type="button" onClick={() => void logout()}>sign-out</button>
    </>
  );
}

const MIA = { id: 'usr_1', username: 'mia', role: 'member', status: 'active', must_reset_password: false };

describe('AuthProvider activity', () => {
  let clock = 1_000_000;

  beforeEach(() => {
    clock = 1_000_000;
    vi.spyOn(Date, 'now').mockImplementation(() => clock);
    api.bootstrapStatus.mockResolvedValue({ bootstrapped: true, setup_allowed: false });
    api.recordActivity.mockResolvedValue(undefined);
  });

  afterEach(() => {
    vi.restoreAllMocks();
    api.me.mockReset();
    api.recordActivity.mockReset();
  });

  it('notes the first thing the person does at once, then once a minute at most, keeping the last of a burst', async () => {
    api.me.mockResolvedValue({ id: 'usr_1', username: 'mia', role: 'member', status: 'active', must_reset_password: false });
    render(<AuthProvider><Who /></AuthProvider>);
    await screen.findByText('in:mia:member');
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    // The page's clock and its timers move together.
    const tick = (ms: number) => act(() => { clock += ms; vi.advanceTimersByTime(ms); });
    try {
      // A page restored a moment ago: the first thing done is noted at once.
      act(() => { window.dispatchEvent(new Event('pointerdown')); });
      expect(api.recordActivity).toHaveBeenCalledTimes(1);
      tick(10_000);
      act(() => { window.dispatchEvent(new Event('keydown')); });
      tick(10_000);
      act(() => { window.dispatchEvent(new Event('wheel')); });
      expect(api.recordActivity).toHaveBeenCalledTimes(1);
      // The burst's last note goes out when its minute is up, not before.
      tick(ACTIVITY_EVERY_MS - 20_001);
      expect(api.recordActivity).toHaveBeenCalledTimes(1);
      tick(1);
      expect(api.recordActivity).toHaveBeenCalledTimes(2);
      // Then nobody touches the page: nothing more is sent.
      tick(ACTIVITY_EVERY_MS * 5);
      expect(api.recordActivity).toHaveBeenCalledTimes(2);
      act(() => { window.dispatchEvent(new Event('touchstart')); });
      expect(api.recordActivity).toHaveBeenCalledTimes(3);
    } finally {
      vi.useRealTimers();
    }
  });

  it('asks who is signed in when a stream says its session ended', async () => {
    api.me.mockResolvedValueOnce({ id: 'usr_1', username: 'mia', role: 'admin', status: 'active', must_reset_password: false })
      .mockResolvedValueOnce({ id: 'usr_1', username: 'mia', role: 'member', status: 'active', must_reset_password: false });
    render(<AuthProvider><Who /></AuthProvider>);
    await screen.findByText('in:mia:admin');
    act(() => { window.dispatchEvent(new Event('flocks:session-check')); });
    expect(await screen.findByText('in:mia:member')).toBeInTheDocument();
  });

  it('says nothing for a signed-out page', async () => {
    api.me.mockRejectedValue({ response: { status: 401 } });
    render(<AuthProvider><Who /></AuthProvider>);
    await waitFor(() => expect(screen.getByText('out')).toBeInTheDocument());
    clock += ACTIVITY_EVERY_MS * 2;
    act(() => { window.dispatchEvent(new Event('pointerdown')); });
    expect(api.recordActivity).not.toHaveBeenCalled();
  });

  it('drops a note whose timer ran late, and keeps a pending note across a profile refresh', async () => {
    api.me.mockResolvedValueOnce(MIA).mockResolvedValueOnce({ ...MIA, role: 'admin' });
    render(<AuthProvider><Who /></AuthProvider>);
    await screen.findByText('in:mia:member');
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    const tick = (ms: number) => act(() => { clock += ms; vi.advanceTimersByTime(ms); });
    try {
      act(() => { window.dispatchEvent(new Event('pointerdown')); });
      tick(10_000);
      act(() => { window.dispatchEvent(new Event('keydown')); });
      // The same account's profile is read again (its role changed): the pending note stays.
      await act(async () => { window.dispatchEvent(new Event('flocks:session-check')); });
      expect(screen.getByText('in:mia:admin')).toBeInTheDocument();
      tick(ACTIVITY_EVERY_MS);
      expect(api.recordActivity).toHaveBeenCalledTimes(2);
      // A note due a minute after the last thing done, but run fifty minutes late: dropped.
      act(() => { window.dispatchEvent(new Event('wheel')); });
      tick(1_000);
      act(() => { window.dispatchEvent(new Event('keydown')); });
      expect(api.recordActivity).toHaveBeenCalledTimes(2);
      clock += 50 * 60_000;
      act(() => { vi.advanceTimersByTime(ACTIVITY_EVERY_MS); });
      expect(api.recordActivity).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it('does not take an answer that comes after a sign-out', async () => {
    api.logout.mockResolvedValue(undefined);
    let answer: (value: unknown) => void = () => {};
    api.me.mockResolvedValueOnce(MIA)
      .mockImplementationOnce(() => new Promise((resolve) => { answer = resolve; }));
    render(<AuthProvider><Who /></AuthProvider>);
    await screen.findByText('in:mia:member');
    act(() => { window.dispatchEvent(new Event('flocks:session-check')); });
    // The check asks quietly: its own 401 would not raise flocks:auth-expired.
    expect(api.me).toHaveBeenLastCalledWith(expect.objectContaining({ quiet: true }));
    // Signed out while the check is under way: its late "still mia" is not taken.
    fireEvent.click(screen.getByRole('button', { name: 'sign-out' }));
    await screen.findByText('out');
    await act(async () => answer({ ...MIA, role: 'admin' }));
    expect(screen.getByText('out')).toBeInTheDocument();
  });

  it('signs out when the session asked about is gone', async () => {
    let refuse: (reason: unknown) => void = () => {};
    api.me.mockResolvedValueOnce(MIA)
      .mockImplementationOnce(() => new Promise((_resolve, reject) => { refuse = reject; }));
    render(<AuthProvider><Who /></AuthProvider>);
    await screen.findByText('in:mia:member');
    act(() => { window.dispatchEvent(new Event('flocks:session-check')); });
    await act(async () => refuse({ response: { status: 401 } }));
    expect(screen.getByText('out')).toBeInTheDocument();
  });

  it('takes only the latest check\'s answer', async () => {
    let first: (value: unknown) => void = () => {};
    api.me.mockResolvedValueOnce(MIA)
      .mockImplementationOnce(() => new Promise((resolve) => { first = resolve; }))
      .mockResolvedValueOnce({ ...MIA, role: 'admin' });
    render(<AuthProvider><Who /></AuthProvider>);
    await screen.findByText('in:mia:member');
    act(() => { window.dispatchEvent(new Event('flocks:session-check')); });
    await act(async () => { window.dispatchEvent(new Event('flocks:session-check')); });
    expect(screen.getByText('in:mia:admin')).toBeInTheDocument();
    // The first check's answer comes last, and is older: not taken.
    await act(async () => first({ ...MIA, role: 'member' }));
    expect(screen.getByText('in:mia:admin')).toBeInTheDocument();
  });
});
