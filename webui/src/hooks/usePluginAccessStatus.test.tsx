import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { status, auth } = vi.hoisted(() => ({
  status: vi.fn(),
  auth: { user: { id: 'u1' } as { id: string } | null },
}));

vi.mock('@/api/pluginAccess', () => ({ pluginAccessAPI: { status } }));
vi.mock('@/contexts/authState', () => ({ useOptionalAuth: () => auth }));

import {
  notifyPluginAccessChanged,
  resetPluginAccessStatusForTests,
  usePluginAccessStatus,
} from './usePluginAccessStatus';

describe('usePluginAccessStatus', () => {
  beforeEach(() => {
    resetPluginAccessStatusForTests();
    status.mockReset();
    auth.user = { id: 'u1' };
  });

  it('is null until answered, then the server answer while the rules are on', async () => {
    status.mockResolvedValue({ data: { enabled: true, isAdmin: false, pending: 2 } });
    const { result } = renderHook(() => usePluginAccessStatus());
    expect(result.current).toBeNull();
    await waitFor(() => expect(result.current).toEqual({ enabled: true, isAdmin: false, pending: 2 }));
  });

  it('counts a failed request, or an answer without enabled, as off', async () => {
    status.mockRejectedValueOnce(new Error('404'));
    const first = renderHook(() => usePluginAccessStatus());
    await waitFor(() => expect(first.result.current?.enabled).toBe(false));

    resetPluginAccessStatusForTests();
    status.mockResolvedValueOnce({ data: '<html>' });
    const second = renderHook(() => usePluginAccessStatus());
    await waitFor(() => expect(second.result.current).toEqual({ enabled: false, isAdmin: false, pending: 0 }));
  });

  it('asks once for every component of one account and again for another account', async () => {
    status.mockResolvedValue({ data: { enabled: true, isAdmin: true, pending: 0 } });
    const a = renderHook(() => usePluginAccessStatus());
    const b = renderHook(() => usePluginAccessStatus());
    await waitFor(() => expect(a.result.current?.enabled).toBe(true));
    expect(b.result.current?.enabled).toBe(true);
    expect(status).toHaveBeenCalledTimes(1);

    auth.user = { id: 'u2' };
    status.mockResolvedValue({ data: { enabled: true, isAdmin: false, pending: 1 } });
    a.rerender();
    expect(a.result.current).toBeNull();
    await waitFor(() => expect(a.result.current?.isAdmin).toBe(false));
    expect(status).toHaveBeenCalledTimes(2);
  });

  it('reloads after a change the page made', async () => {
    status.mockResolvedValueOnce({ data: { enabled: true, isAdmin: true, pending: 3 } })
      .mockResolvedValueOnce({ data: { enabled: true, isAdmin: true, pending: 2 } });
    const { result } = renderHook(() => usePluginAccessStatus());
    await waitFor(() => expect(result.current?.pending).toBe(3));
    act(() => notifyPluginAccessChanged());
    await waitFor(() => expect(result.current?.pending).toBe(2));
  });

  it('is off without a signed-in user and asks nothing', () => {
    auth.user = null;
    const { result } = renderHook(() => usePluginAccessStatus());
    expect(result.current?.enabled).toBe(false);
    expect(status).not.toHaveBeenCalled();
  });
});
