import { describe, expect, it, vi } from 'vitest';

const get = vi.hoisted(() => vi.fn());
vi.mock('./client', () => ({ default: { get, post: vi.fn() } }));

import { authApi } from './auth';

describe('the password rules request', () => {
  it('is quiet: a late 401 does not sign out whoever is signed in by then', async () => {
    get.mockResolvedValue({ data: { min_length: 10 } });
    const controller = new AbortController();
    const rules = await authApi.passwordRules({ signal: controller.signal });
    expect(rules.min_length).toBe(10);
    expect(get).toHaveBeenCalledWith('/api/auth/password-rules', expect.objectContaining({ quietAuth: true, signal: controller.signal }));
  });
});
