import { render, screen } from '@testing-library/react';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { HubSceneSuite } from '@/api/hub';

vi.mock('react-i18next', async (importOriginal) => ({
  ...(await importOriginal<typeof import('react-i18next')>()),
  useTranslation: () => ({ i18n: { language: 'zh-CN' }, t: (key: string) => key }),
}));
vi.mock('@/hooks/useSessionChat', () => ({
  useSessionChat: () => ({ sessionId: null, error: null, retry: vi.fn(), createAndSend: vi.fn(), pendingOptimisticMessage: null, consumePendingOptimisticMessage: vi.fn() }),
}));
vi.mock('@/components/common/useRexComposerControls', () => ({
  useRexComposerControls: () => ({ rexAgentName: 'rex', rexModelAuto: false, rexModel: null }),
}));
vi.mock('@/components/common/SessionChat', () => ({
  __esModule: true,
  default: ({ welcomeContent }: { welcomeContent?: ReactNode }) => <div data-testid="session-chat">{welcomeContent}</div>,
}));
const api = vi.hoisted(() => ({ config: vi.fn() }));
vi.mock('@/api/sceneSuites', async (importOriginal) => {
  const original = await importOriginal<typeof import('@/api/sceneSuites')>();
  return { ...original, sceneSuitesAPI: { ...original.sceneSuitesAPI, ...api } };
});

import SceneWorkbench from './SceneWorkbench';

const suite = (over: Partial<HubSceneSuite> = {}) => ({
  id: 'demo', name: 'Demo', nameCn: '演示', version: '1.0.0', installedVersion: '1.0.0', state: 'installed', installed: true,
  canMaintain: true, configured: false, configState: 'failed', ...over,
}) as HubSceneSuite;

const failedCheck = {
  ok: false, checkedAt: 1, configVersion: 0, packageVersion: '1.0.0', message: '验证未通过：场景工作区未登记，请重新安装',
  checks: [{ id: 'entry', label: '场景工作区入口', ok: false, detail: '场景工作区未登记，请重新安装' }],
};

beforeEach(() => {
  vi.clearAllMocks();
});

describe('the workbench of a scene whose check did not pass', () => {
  it('says why, from the check kept with its configuration', async () => {
    api.config.mockResolvedValue({ data: { suiteId: 'demo', declared: false, fields: [], values: {}, version: 0, missing: [], problems: {}, versions: [], validation: failedCheck } });
    render(<SceneWorkbench suite={suite()} zh />);
    expect(await screen.findByTestId('scene-workbench-check-failed')).toHaveTextContent('验证未通过：场景工作区未登记，请重新安装');
  });

  it('says nothing of a check while the scene only waits for its configuration', async () => {
    api.config.mockResolvedValue({ data: { suiteId: 'demo', declared: true, fields: [], values: {}, version: 0, missing: [], problems: {}, versions: [], validation: null } });
    render(<SceneWorkbench suite={suite({ configState: 'unconfigured' })} zh />);
    await screen.findByTestId('session-chat');
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(screen.queryByTestId('scene-workbench-check-failed')).not.toBeInTheDocument();
  });
});
