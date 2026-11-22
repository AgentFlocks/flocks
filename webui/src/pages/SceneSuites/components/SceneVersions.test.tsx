import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import SceneVersions from './SceneVersions';
import type { HubSceneSuite } from '@/api/hub';
import type { SceneDetail, SceneUpdateCheck } from '@/api/sceneSuites';

vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key: string) => key, i18n: { language: 'zh-CN' } }),
}));

const SUITE = {
  id: 'demo', name: 'demo', version: '1.1.0', installedVersion: '1.0.0', edition: 'oss', state: 'updateAvailable',
  installed: true, enabled: true, configured: true, canMaintain: true,
} as HubSceneSuite;
const DETAIL = {
  suite: SUITE, versions: [], updateRecords: [], localVersion: '1.1.0', installedVersion: '1.0.0', sourceLabel: '内置场景',
} as unknown as SceneDetail;
const CHECK: SceneUpdateCheck = {
  ok: false, targetVersion: '1.1.0', incompatible: {}, prepared: {}, message: null,
  missing: [
    { key: 'owner', label: '负责人', type: 'string', required: true },
    { key: 'token', label: '令牌', type: 'secret', required: true },
  ],
} as unknown as SceneUpdateCheck;

describe('SceneVersions', () => {
  it('takes a secret the new version adds in a password field and hands it apart from the plain values', async () => {
    const onSavePrepared = vi.fn().mockResolvedValue(undefined);
    render(<SceneVersions suite={SUITE} detail={DETAIL} check={CHECK} onSavePrepared={onSavePrepared} />);
    const secret = screen.getByPlaceholderText('versions.prepareSecretPlaceholder');
    expect(secret).toHaveAttribute('type', 'password');
    await userEvent.type(secret, 't0k');
    await userEvent.type(screen.getAllByRole('textbox')[0], '安全组');
    await userEvent.click(screen.getByRole('button', { name: 'versions.prepareSave' }));
    expect(onSavePrepared).toHaveBeenCalledWith({ owner: '安全组' }, { token: 't0k' });
    expect(secret).toHaveValue('');
  });
});
