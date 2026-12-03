import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { client, sceneSuitesAPI } = vi.hoisted(() => ({
  client: { post: vi.fn() },
  sceneSuitesAPI: { use: vi.fn(), attachSession: vi.fn() },
}));
vi.mock('@/api/client', () => ({ default: client }));
vi.mock('@/api/sceneSuites', () => ({ sceneSuitesAPI }));
vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (_key: string, options?: { defaultValue?: string }) => options?.defaultValue ?? _key }),
}));

import SceneUseDock from './SceneUseDock';
import { openSceneForUse, sceneStartPrompt, sceneUseState } from '@/pages/SceneSuites/useScene';

beforeEach(() => {
  vi.clearAllMocks();
});

describe('开始使用场景', () => {
  it('opens a session for a scene without a WebUI and marks it for the entry', async () => {
    sceneSuitesAPI.use.mockResolvedValue({ data: { kind: 'session', title: 'Rex · 资产暴露巡检', context: 'ctx', name: '资产暴露巡检' } });
    client.post.mockResolvedValueOnce({ data: { id: 'ses_1' } }).mockResolvedValue({ data: {} });
    sceneSuitesAPI.attachSession.mockResolvedValue({ data: {} });
    const navigate = vi.fn();
    await openSceneForUse({ id: 'asset-check' }, navigate);
    expect(navigate).toHaveBeenCalledWith('/sessions/ses_1', { state: { sceneUse: { suiteId: 'asset-check', name: '资产暴露巡检', sessionId: 'ses_1' } } });
    const [, options] = navigate.mock.calls[0];
    expect(sceneUseState(options.state, 'ses_1')?.name).toBe('资产暴露巡检');
    // Another session keeps nothing of it.
    expect(sceneUseState(options.state, 'ses_2')).toBeNull();
    expect(sceneUseState(null, 'ses_1')).toBeNull();
  });

  it('fills the message box and goes once the first message is sent', () => {
    const setInput = vi.fn();
    const onSent = vi.fn();
    const { rerender } = render(<SceneUseDock name="资产暴露巡检" sending={false} setInput={setInput} onSent={onSent} />);
    fireEvent.click(screen.getByRole('button', { name: '开始使用场景' }));
    expect(setInput).toHaveBeenCalledWith(sceneStartPrompt('资产暴露巡检'));
    expect(sceneStartPrompt('资产暴露巡检')).toContain('明确确认后再启动任务');
    expect(onSent).not.toHaveBeenCalled();
    rerender(<SceneUseDock name="资产暴露巡检" sending setInput={setInput} onSent={onSent} />);
    rerender(<SceneUseDock name="资产暴露巡检" sending={false} setInput={setInput} onSent={onSent} />);
    expect(onSent).toHaveBeenCalledTimes(1);
  });
});
