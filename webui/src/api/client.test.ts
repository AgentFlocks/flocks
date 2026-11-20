import { AxiosError, type InternalAxiosRequestConfig } from 'axios';
import { afterEach, describe, expect, it, vi } from 'vitest';
import client, { resolveApiBaseURL, shouldDisableApiTimeout } from './client';

describe('resolveApiBaseURL', () => {
  it('returns the configured URL when no current origin is provided', () => {
    expect(resolveApiBaseURL('http://127.0.0.1:8000', undefined)).toBe('http://127.0.0.1:8000');
  });

  it('keeps the configured URL when current origin already matches', () => {
    expect(resolveApiBaseURL('http://127.0.0.1:8000', 'http://127.0.0.1:5173')).toBe('http://127.0.0.1:8000');
  });

  it('rewrites loopback aliases to the current page host', () => {
    expect(resolveApiBaseURL('http://127.0.0.1:8000', 'http://localhost:5173')).toBe('http://localhost:8000');
    expect(resolveApiBaseURL('http://localhost:9000', 'http://127.0.0.1:5173')).toBe('http://127.0.0.1:9000');
  });

  it('does not rewrite non-loopback hosts', () => {
    expect(resolveApiBaseURL('http://10.0.0.8:8000', 'http://localhost:5173')).toBe('http://10.0.0.8:8000');
  });
});

describe('shouldDisableApiTimeout', () => {
  it('disables timeout for session interaction mutations', () => {
    expect(shouldDisableApiTimeout('/api/session', 'post')).toBe(true);
    expect(shouldDisableApiTimeout('/api/session/sess-1/message', 'post')).toBe(true);
    expect(shouldDisableApiTimeout('/api/session/sess-1/prompt_async', 'post')).toBe(true);
    expect(shouldDisableApiTimeout('/api/session/sess-1/prompt_queue', 'post')).toBe(true);
    expect(shouldDisableApiTimeout('/api/session/sess-1/prompt_queue/item-1', 'patch')).toBe(true);
    expect(shouldDisableApiTimeout('/api/session/sess-1/prompt_queue/item-1', 'delete')).toBe(true);
    expect(shouldDisableApiTimeout('/api/session/sess-1/prompt_queue/item-1/run_now', 'post')).toBe(true);
    expect(shouldDisableApiTimeout('/api/session/sess-1/command', 'post')).toBe(true);
    expect(shouldDisableApiTimeout('/api/session/sess-1/abort', 'post')).toBe(true);
  });

  it('disables timeout for question replies and rejects', () => {
    expect(shouldDisableApiTimeout('/api/question/question-1/reply', 'post')).toBe(true);
    expect(shouldDisableApiTimeout('/api/question/question-1/reject', 'post')).toBe(true);
  });

  it('keeps timeout for normal read endpoints', () => {
    expect(shouldDisableApiTimeout('/api/session', 'get')).toBe(false);
    expect(shouldDisableApiTimeout('/api/session/sess-1', 'get')).toBe(false);
    expect(shouldDisableApiTimeout('/api/session/sess-1/message', 'get')).toBe(false);
    expect(shouldDisableApiTimeout('/api/question/session/sess-1/pending', 'get')).toBe(false);
    expect(shouldDisableApiTimeout('/api/workflow', 'post')).toBe(false);
  });
});

describe('a quiet request', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  const refuse401 = async (config: InternalAxiosRequestConfig) => {
    throw new AxiosError('Unauthorized', 'ERR_BAD_REQUEST', config, null, {
      status: 401, statusText: 'Unauthorized', data: { detail: '请先登录' }, headers: {}, config,
    });
  };

  it('keeps its 401 to itself: no sign-out for the page, no error logged', async () => {
    const expired = vi.fn();
    window.addEventListener('flocks:auth-expired', expired);
    const logged = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    try {
      await expect(client.get('/api/auth/me', { quietAuth: true, adapter: refuse401 })).rejects.toBeInstanceOf(AxiosError);
      expect(expired).not.toHaveBeenCalled();
      expect(logged).not.toHaveBeenCalled();
      // The same 401 on an ordinary request signs the page out.
      await expect(client.get('/api/auth/me', { adapter: refuse401 })).rejects.toBeInstanceOf(AxiosError);
      expect(expired).toHaveBeenCalledTimes(1);
    } finally {
      window.removeEventListener('flocks:auth-expired', expired);
    }
  });

  it('logs nothing when it withdraws itself', async () => {
    const logged = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const controller = new AbortController();
    controller.abort();
    await expect(client.get('/api/auth/me', { quietAuth: true, signal: controller.signal })).rejects.toBeTruthy();
    expect(logged).not.toHaveBeenCalled();
  });
});
