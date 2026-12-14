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

const terms = () => screen.getAllByRole('term').map((term) => term.textContent);

describe('SceneVersions', () => {
  it('leaves the versions to the card: the info box lists only the source and the install path', () => {
    render(<SceneVersions suite={SUITE} detail={{ ...DETAIL, installPath: '/srv/flocks/scenes/demo' }} check={null} onSavePrepared={vi.fn()} />);
    expect(terms()).toEqual(['versions.source', 'versions.installPath']);
    expect(screen.getByText('/srv/flocks/scenes/demo')).toBeInTheDocument();
    expect(screen.getByText('versions.current v1.0.0')).toBeInTheDocument();
    expect(screen.getByText('versions.updatableTo')).toBeInTheDocument();
    expect(screen.getByText('versions.newVersion')).toBeInTheDocument();
  });

  it('shows the version an install would bring on the card of a scene not installed', () => {
    const suite = { ...SUITE, installed: false, state: 'available', installedVersion: null } as unknown as HubSceneSuite;
    render(<SceneVersions suite={suite} detail={{ ...DETAIL, suite, installedVersion: null }} check={null} onSavePrepared={vi.fn()} />);
    expect(terms()).toEqual(['versions.source']);
    expect(screen.getByText('versions.installable v1.1.0')).toBeInTheDocument();
    expect(screen.queryByText(/versions\.current/)).not.toBeInTheDocument();
  });

  it('calls an installed scene up to date when the catalog has no other version', () => {
    const suite = { ...SUITE, state: 'installed', installedVersion: '1.1.0' } as unknown as HubSceneSuite;
    render(<SceneVersions suite={suite} detail={{ ...DETAIL, suite, installedVersion: '1.1.0' }} check={null} onSavePrepared={vi.fn()} />);
    expect(screen.getByText('versions.current v1.1.0')).toBeInTheDocument();
    expect(screen.getByText('versions.upToDate')).toBeInTheDocument();
    expect(screen.queryByText(/versions\.localVersion/)).not.toBeInTheDocument();
  });

  it('offers the update, and takes what the new version adds, on the card of an incomplete install of an older version', () => {
    // A part the installed version lists is missing and the catalog moved on: the update puts
    // the new version in place, parts and all, once what it adds to the configuration is filled in.
    const suite = { ...SUITE, state: 'partial', installedVersion: '1.0.0' } as unknown as HubSceneSuite;
    render(<SceneVersions suite={suite} detail={{ ...DETAIL, suite }} check={CHECK} onSavePrepared={vi.fn()} />);
    expect(screen.getByText('versions.current v1.0.0')).toBeInTheDocument();
    expect(screen.getByText('versions.updatableTo')).toBeInTheDocument();
    expect(screen.getByText('versions.newVersion')).toBeInTheDocument();
    expect(screen.queryByText(/versions\.localVersion/)).not.toBeInTheDocument();
    expect(screen.getByText('versions.prepareTitle')).toBeInTheDocument();
  });

  it('keeps the catalog version on the card of an incomplete install newer than the catalog', () => {
    const suite = { ...SUITE, state: 'partial', installedVersion: '1.2.0' } as unknown as HubSceneSuite;
    render(<SceneVersions suite={suite} detail={{ ...DETAIL, suite, installedVersion: '1.2.0' }} check={null} onSavePrepared={vi.fn()} />);
    expect(screen.getByText('versions.current v1.2.0')).toBeInTheDocument();
    expect(screen.getByText('versions.localVersion v1.1.0')).toBeInTheDocument();
    expect(screen.queryByText('versions.updatableTo')).not.toBeInTheDocument();
    expect(screen.queryByText('versions.upToDate')).not.toBeInTheDocument();
  });

  it('says the installed version was not recorded and still shows the catalog version', () => {
    // Its workspace installed on its own: partial, the suite's own version never recorded.
    const suite = { ...SUITE, version: '1.0.3', state: 'partial', installedVersion: null } as unknown as HubSceneSuite;
    render(<SceneVersions suite={suite} detail={{ ...DETAIL, suite, localVersion: '1.0.3', installedVersion: null }} check={null} onSavePrepared={vi.fn()} />);
    expect(screen.getByText('versions.current versions.notRecorded')).toBeInTheDocument();
    expect(screen.getByText('versions.localVersion v1.0.3')).toBeInTheDocument();
    expect(screen.queryByText('versions.upToDate')).not.toBeInTheDocument();
  });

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
