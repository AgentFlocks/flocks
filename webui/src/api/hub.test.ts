import { afterEach, describe, expect, it, vi } from 'vitest';

describe('hubAPI.installStream', () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    vi.unstubAllGlobals();
    vi.resetModules();
  });

  it('posts to the configured API base with credentials', async () => {
    vi.stubEnv('VITE_API_BASE_URL', 'http://api.example.test:8000');

    const chunk = new TextEncoder().encode(
      'data: {"event":"complete","id":"soc-workspace","type":"component","name":"SOC Workspace","total":0}\n\n',
    );
    const reader = {
      read: vi.fn()
        .mockResolvedValueOnce({ done: false, value: chunk })
        .mockResolvedValueOnce({ done: true, value: undefined }),
    };
    const response = {
      ok: true,
      status: 200,
      body: { getReader: () => reader },
    } as unknown as Response;
    const fetchMock = vi.fn(async () => response);
    vi.stubGlobal('fetch', fetchMock);

    const { hubAPI } = await import('./hub');
    const onProgress = vi.fn();

    await hubAPI.installStream('component', 'soc-workspace', onProgress);

    expect(fetchMock).toHaveBeenCalledWith(
      'http://api.example.test:8000/api/hub/plugins/component/soc-workspace/install/stream',
      expect.objectContaining({
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ scope: 'global' }),
      }),
    );
    expect(onProgress).toHaveBeenCalledWith(expect.objectContaining({ event: 'complete' }));
  });

  it('preserves the backend detail when an install is rejected before streaming', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      ok: false,
      status: 403,
      json: async () => ({ detail: '该套件需要授权后才能安装' }),
    }));
    const { hubAPI } = await import('./hub');
    await expect(hubAPI.installStream('component', 'pro-scene', vi.fn()))
      .rejects.toThrow('该套件需要授权后才能安装');
  });

  it.each([
    // The service's exception handler puts the route's `detail` under `message`; there is no `detail`.
    ['a refusal', 403, '该套件需要授权后才能安装', '该套件需要授权后才能安装'],
    ['a structured refusal', 409, { code: 'hub_guided_install', message: '该插件通过 Rex 会话安装' }, '该插件通过 Rex 会话安装'],
  ])('says why the service rejected an install before streaming: %s', async (_name, status, message, expected) => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      ok: false,
      status,
      json: async () => ({ error: 'HTTPException', message }),
    }));

    const { hubAPI } = await import('./hub');

    await expect(hubAPI.installStream('component', 'pro-scene', vi.fn())).rejects.toThrow(expected);
  });

  it('keeps the code of a structured refusal before streaming (scene_busy)', async () => {
    const busy = '该场景正在安装、更新或卸载，请等这次操作结束后再试。';
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      ok: false,
      status: 409,
      json: async () => ({ error: 'HTTPException', message: { code: 'scene_busy', message: busy } }),
    }));
    const { hubAPI } = await import('./hub');
    const error = await hubAPI.updateStream('component', 'scene', vi.fn()).catch((err: unknown) => err);
    expect(error).toMatchObject({ status: 409, message: busy, detail: { code: 'scene_busy', message: busy } });
  });

  it('falls back to the HTTP status for a non-JSON error response', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      ok: false,
      status: 502,
      json: async () => { throw new Error('not JSON'); },
    }));
    const { hubAPI } = await import('./hub');
    await expect(hubAPI.installStream('component', 'scene', vi.fn())).rejects.toThrow('HTTP 502');
  });

  it('treats a stream that ends without its closing event as an unknown result', async () => {
    const chunk = new TextEncoder().encode(
      'data: {"event":"start","id":"demo","type":"component","name":"Demo","total":1}\n\n',
    );
    const reader = {
      read: vi.fn()
        .mockResolvedValueOnce({ done: false, value: chunk })
        .mockResolvedValueOnce({ done: true, value: undefined }),
    };
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, body: { getReader: () => reader } }) as unknown as Response));
    const { hubAPI, HUB_STREAM_INCOMPLETE } = await import('./hub');
    const onProgress = vi.fn();

    const failure = await hubAPI.installStream('component', 'demo', onProgress).catch((error: unknown) => error);

    expect(onProgress).toHaveBeenCalledTimes(1);
    expect((failure as { detail?: { code?: string } }).detail?.code).toBe(HUB_STREAM_INCOMPLETE);
  });
});
