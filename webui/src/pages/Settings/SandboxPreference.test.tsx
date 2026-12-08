import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import SandboxPreference from './SandboxPreference';
import { ToastProvider } from '@/components/common/Toast';
import { backendError } from '@/test/helpers';
import type { SandboxConfig, SandboxSetup } from '@/api/sandboxConfig';

const { sandboxConfigApi, copyText } = vi.hoisted(() => ({
  sandboxConfigApi: { get: vi.fn(), update: vi.fn(), startSetup: vi.fn() },
  copyText: vi.fn(),
}));

vi.mock('@/api/sandboxConfig', () => ({ sandboxConfigApi }));
vi.mock('@/utils/clipboard', () => ({ copyText }));

// Keys with their values, so a test can tell which sentence was shown and with what.
vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, options?: Record<string, unknown>) => (
      options && Object.keys(options).length > 0 ? `${key} ${JSON.stringify(options)}` : key
    ),
  }),
}));

function sandbox(overrides: Partial<SandboxConfig> = {}): SandboxConfig {
  return {
    enabled: false,
    engine: { state: 'ready', version: '29.10.1', detail: null },
    image: 'python:slim',
    imageState: 'ready',
    bundleAvailable: false,
    installCommand: null,
    startCommand: null,
    account: 'flocks',
    ...overrides,
  };
}

function renderPreference() {
  return render(
    <ToastProvider>
      <SandboxPreference />
    </ToastProvider>,
  );
}

const theSwitch = () => screen.getByRole('switch', { name: 'sandboxMode' });
const querySwitch = () => screen.queryByRole('switch', { name: 'sandboxMode' });

describe('SandboxPreference', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    copyText.mockResolvedValue(undefined);
  });

  it('shows that Docker and the image are ready and turns sandbox mode on', async () => {
    sandboxConfigApi.get.mockResolvedValue(sandbox());
    sandboxConfigApi.update.mockResolvedValue(sandbox({ enabled: true }));
    renderPreference();

    expect(querySwitch()).not.toBeInTheDocument();

    expect(await screen.findByText('sandboxReady {"version":"29.10.1","image":"python:slim"}')).toBeInTheDocument();
    expect(theSwitch()).toBeEnabled();
    expect(theSwitch()).toHaveAttribute('aria-checked', 'false');

    await userEvent.click(theSwitch());

    await waitFor(() => expect(theSwitch()).toHaveAttribute('aria-checked', 'true'));
    expect(sandboxConfigApi.update).toHaveBeenCalledWith(true);
    expect(await screen.findByText('sandboxEnabled')).toBeInTheDocument();
  });

  it('keeps the whole preference hidden when the server marks it invisible', async () => {
    let finish: (value: SandboxConfig) => void = () => {};
    sandboxConfigApi.get.mockReturnValue(new Promise<SandboxConfig>((resolve) => { finish = resolve; }));
    const { container } = renderPreference();

    expect(querySwitch()).not.toBeInTheDocument();
    await act(async () => finish(sandbox({ visible: false, enabled: true })));
    expect(container).toBeEmptyDOMElement();
  });

  it('says the first enabling takes a while, while the image is loaded', async () => {
    sandboxConfigApi.get.mockResolvedValue(sandbox({ imageState: 'bundled', bundleAvailable: true }));
    let finish: (value: SandboxConfig) => void = () => {};
    sandboxConfigApi.update.mockReturnValue(new Promise<SandboxConfig>((resolve) => { finish = resolve; }));
    renderPreference();

    expect(await screen.findByText('sandboxReadyImagePackaged {"version":"29.10.1","image":"python:slim"}')).toBeInTheDocument();
    await userEvent.click(theSwitch());

    expect(await screen.findByText('sandboxPreparing')).toBeInTheDocument();
    expect(theSwitch()).toBeDisabled();
    // Nothing to check again while the request is under way.
    expect(screen.queryByRole('button', { name: 'sandboxRecheck' })).not.toBeInTheDocument();

    finish(sandbox({ enabled: true }));
    expect(await screen.findByText('sandboxReady {"version":"29.10.1","image":"python:slim"}')).toBeInTheDocument();
  });

  it('gives the command that installs the packaged Docker when the server has none', async () => {
    const installCommand = 'sudo sh /opt/flocks/sandbox/install-docker.sh --user flocks';
    sandboxConfigApi.get.mockResolvedValue(sandbox({
      engine: { state: 'not_installed', version: null, detail: null },
      imageState: 'unknown',
      bundleAvailable: true,
      installCommand,
    }));
    renderPreference();

    expect(await screen.findByText('sandboxNotInstalledPackaged')).toBeInTheDocument();
    expect(screen.getByText(installCommand)).toBeInTheDocument();
    // Cannot be turned on while no sandbox can run.
    expect(theSwitch()).toBeDisabled();

    await userEvent.click(screen.getByRole('button', { name: 'sandboxCopyCommand' }));
    expect(copyText).toHaveBeenCalledWith(installCommand);
    expect(await screen.findByRole('button', { name: 'sandboxCommandCopied' })).toBeInTheDocument();
  });

  it('gives no command for root when the package directory is not root\'s own', async () => {
    // An install an ordinary account owns: the server gives no command, the page says who installs it.
    sandboxConfigApi.get.mockResolvedValue(sandbox({
      engine: { state: 'not_installed', version: null, detail: null },
      imageState: 'unknown',
      bundleAvailable: true,
      installCommand: null,
    }));
    renderPreference();

    expect(await screen.findByText('sandboxNotInstalledPackagedAdmin')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'sandboxCopyCommand' })).not.toBeInTheDocument();
    expect(theSwitch()).toBeDisabled();
  });

  it('says so when another configuration fixes the mode', async () => {
    sandboxConfigApi.get.mockResolvedValue(sandbox());
    sandboxConfigApi.update.mockRejectedValue(backendError(409, {
      code: 'overridden',
      message: 'sandbox.mode stays off: a configuration that takes precedence over flocks.json sets it',
    }));
    renderPreference();

    await screen.findByText('sandboxReady {"version":"29.10.1","image":"python:slim"}');
    await userEvent.click(theSwitch());

    expect(await screen.findByText('sandboxEnableFailed')).toBeInTheDocument();
    expect(screen.getByText('sandboxRefusedOverridden {"image":"python:slim"}')).toBeInTheDocument();
    expect(screen.queryByText('sandboxEnabled')).not.toBeInTheDocument();
    expect(theSwitch()).toHaveAttribute('aria-checked', 'false');
  });

  it('never says it changed when the server reports it did not', async () => {
    sandboxConfigApi.get.mockResolvedValue(sandbox());
    // A 200 whose state is not what was asked for: what is in effect is what counts.
    sandboxConfigApi.update.mockResolvedValue(sandbox({ enabled: false }));
    renderPreference();

    await screen.findByText('sandboxReady {"version":"29.10.1","image":"python:slim"}');
    await userEvent.click(theSwitch());

    expect(await screen.findByText('sandboxEnableFailed')).toBeInTheDocument();
    expect(screen.getByText('sandboxRefusedOverridden')).toBeInTheDocument();
    expect(screen.queryByText('sandboxEnabled')).not.toBeInTheDocument();
    expect(theSwitch()).toHaveAttribute('aria-checked', 'false');
  });

  it('checks again when asked, and enables the switch once Docker is there', async () => {
    sandboxConfigApi.get
      .mockResolvedValueOnce(sandbox({ engine: { state: 'not_installed', version: null, detail: null }, imageState: 'unknown' }))
      .mockResolvedValueOnce(sandbox());
    renderPreference();

    expect(await screen.findByText('sandboxNotInstalled')).toBeInTheDocument();
    expect(theSwitch()).toBeDisabled();

    await userEvent.click(screen.getByRole('button', { name: 'sandboxRecheck' }));

    expect(await screen.findByText('sandboxReady {"version":"29.10.1","image":"python:slim"}')).toBeInTheDocument();
    expect(theSwitch()).toBeEnabled();
    expect(sandboxConfigApi.get).toHaveBeenCalledTimes(2);
  });

  it.each([
    ['not_running', 'sandboxNotRunning', 'sudo systemctl start docker'],
    ['permission_denied', 'sandboxPermissionDenied {"account":"flocks"}', 'sudo usermod -aG docker flocks'],
  ] as const)('says what to do on the server when Docker is %s', async (state, text, command) => {
    sandboxConfigApi.get.mockResolvedValue(sandbox({
      engine: { state, version: null, detail: 'the line Docker printed' },
      imageState: 'unknown',
      // What the server says starts Docker there (Linux); the page adds none of its own.
      startCommand: state === 'not_running' ? 'sudo systemctl start docker' : null,
    }));
    renderPreference();

    expect(await screen.findByText(text)).toBeInTheDocument();
    expect(screen.getByText(command)).toBeInTheDocument();
    expect(screen.getByText('the line Docker printed')).toBeInTheDocument();
    expect(theSwitch()).toBeDisabled();
  });

  it('gives no command to start Docker where the server has none to give', async () => {
    sandboxConfigApi.get.mockResolvedValue(sandbox({
      engine: { state: 'not_running', version: null, detail: null },
      imageState: 'unknown',
    }));
    renderPreference();

    expect(await screen.findByText('sandboxNotRunning')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'sandboxCopyCommand' })).not.toBeInTheDocument();
  });

  it('warns that tools are refused when sandbox mode is on and Docker is gone, and still lets it be turned off', async () => {
    sandboxConfigApi.get.mockResolvedValue(sandbox({
      enabled: true,
      engine: { state: 'not_running', version: null, detail: null },
      imageState: 'unknown',
    }));
    sandboxConfigApi.update.mockResolvedValue(sandbox({
      engine: { state: 'not_running', version: null, detail: null },
      imageState: 'unknown',
    }));
    renderPreference();

    expect(await screen.findByText('sandboxEnabledButUnavailable sandboxNotRunning')).toBeInTheDocument();
    expect(theSwitch()).toBeEnabled();

    await userEvent.click(theSwitch());

    expect(sandboxConfigApi.update).toHaveBeenCalledWith(false);
    await waitFor(() => expect(theSwitch()).toHaveAttribute('aria-checked', 'false'));
    expect(await screen.findByText('sandboxDisabled')).toBeInTheDocument();
    // Off again, and not to be turned on while Docker is down.
    expect(theSwitch()).toBeDisabled();
  });

  it('says why enabling was refused, in words and with what Docker said, and checks the status again', async () => {
    sandboxConfigApi.get
      .mockResolvedValueOnce(sandbox({ imageState: 'missing' }))
      .mockResolvedValueOnce(sandbox({ imageState: 'missing' }));
    sandboxConfigApi.update.mockRejectedValue(backendError(409, {
      code: 'image_unavailable',
      message: 'Sandbox image python:slim is not available: no such host',
      reason: 'dial tcp: lookup registry-1.docker.io: no such host',
    }));
    renderPreference();

    expect(await screen.findByText('sandboxReadyImageMissing {"version":"29.10.1","image":"python:slim"}')).toBeInTheDocument();
    await userEvent.click(theSwitch());

    expect(await screen.findByText('sandboxEnableFailed')).toBeInTheDocument();
    expect(screen.getByText(
      'sandboxRefusedImage {"image":"python:slim"} dial tcp: lookup registry-1.docker.io: no such host',
    )).toBeInTheDocument();
    expect(theSwitch()).toHaveAttribute('aria-checked', 'false');
    await waitFor(() => expect(sandboxConfigApi.get).toHaveBeenCalledTimes(2));
  });

  it('shows the reason the service gave when the refusal is not one of the known ones', async () => {
    sandboxConfigApi.get.mockResolvedValue(sandbox());
    sandboxConfigApi.update.mockRejectedValue(backendError(403, '仅管理员可执行该操作'));
    renderPreference();

    await screen.findByText('sandboxReady {"version":"29.10.1","image":"python:slim"}');
    await userEvent.click(theSwitch());

    expect(await screen.findByText('sandboxEnableFailed')).toBeInTheDocument();
    expect(screen.getByText('仅管理员可执行该操作')).toBeInTheDocument();
  });

  it('says so when the setting cannot be read, and lets the reader try again', async () => {
    sandboxConfigApi.get
      .mockRejectedValueOnce(backendError(503, '配置服务暂时不可用'))
      .mockResolvedValueOnce(sandbox());
    renderPreference();

    expect(await screen.findByText('sandboxLoadFailed 配置服务暂时不可用')).toBeInTheDocument();
    // In its row, under its title, like every other preference; only the switch is left out.
    expect(screen.getByRole('heading', { name: 'sandboxMode' })).toBeInTheDocument();
    expect(querySwitch()).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: 'sandboxRecheck' }));

    expect(await screen.findByText('sandboxReady {"version":"29.10.1","image":"python:slim"}')).toBeInTheDocument();
    expect(theSwitch()).toBeEnabled();
  });

  describe('installing Docker from the page', () => {
    const installCommand = 'sudo sh /opt/flocks/sandbox/install-docker.sh --user flocks';
    const setup = (overrides: Partial<SandboxSetup> = {}): SandboxSetup => ({
      available: true, state: 'idle', detail: null, restartsService: true, ...overrides,
    });
    const noDocker = (overrides: Partial<SandboxConfig> = {}) => sandbox({
      engine: { state: 'not_installed', version: null, detail: null },
      imageState: 'unknown',
      bundleAvailable: true,
      installCommand,
      setup: setup(),
      ...overrides,
    });
    const installButton = () => screen.getByRole('button', { name: 'sandboxSetupAction' });
    // The page asks about every two seconds while it follows a run.
    const soon = { timeout: 6000 };
    let confirm: ReturnType<typeof vi.spyOn>;

    beforeEach(() => {
      confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
    });

    afterEach(() => {
      confirm.mockRestore();
    });

    it('offers the install where the server can have it done, and keeps the command for a terminal', async () => {
      sandboxConfigApi.get.mockResolvedValue(noDocker());
      renderPreference();

      expect(await screen.findByText('sandboxNotInstalledOneClick')).toBeInTheDocument();
      expect(installButton()).toBeEnabled();
      expect(screen.getByText(installCommand)).toBeInTheDocument();
      expect(theSwitch()).toBeDisabled();
    });

    it('offers nothing where the server cannot have it done', async () => {
      sandboxConfigApi.get.mockResolvedValue(noDocker({ setup: setup({ available: false }) }));
      renderPreference();

      expect(await screen.findByText('sandboxNotInstalledPackaged')).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: 'sandboxSetupAction' })).not.toBeInTheDocument();
    });

    it('asks first, and starts nothing when the answer is no', async () => {
      confirm.mockReturnValue(false);
      sandboxConfigApi.get.mockResolvedValue(noDocker());
      renderPreference();
      await screen.findByText('sandboxNotInstalledOneClick');

      await userEvent.click(installButton());

      // Says what it does to the machine: root, the docker group, the restart.
      expect(confirm).toHaveBeenCalledWith(expect.stringContaining('sandboxSetupConfirmRestart {"account":"flocks"}'));
      expect(sandboxConfigApi.startSetup).not.toHaveBeenCalled();
      expect(installButton()).toBeEnabled();
    });

    it('follows the install to the end: what the installer says, the restart, then Docker ready', async () => {
      sandboxConfigApi.get.mockResolvedValueOnce(noDocker());
      sandboxConfigApi.startSetup.mockResolvedValue(noDocker({ setup: setup({ state: 'running' }) }));
      renderPreference();
      await screen.findByText('sandboxNotInstalledOneClick');

      sandboxConfigApi.get
        .mockResolvedValueOnce(noDocker({ setup: setup({ state: 'running', detail: 'one\ntwo\nthree\n导入沙箱镜像 python:slim ...' }) }))
        // The service restarts at the end: one ask goes unanswered.
        .mockRejectedValueOnce(new Error('Network Error'))
        .mockResolvedValue(sandbox({ bundleAvailable: true, installCommand, setup: setup({ available: false }) }));
      await userEvent.click(installButton());

      expect(sandboxConfigApi.startSetup).toHaveBeenCalledTimes(1);
      expect(await screen.findByText('sandboxSetupRunning')).toBeInTheDocument();
      // Nothing else can be asked for meanwhile.
      expect(screen.queryByRole('button', { name: 'sandboxSetupAction' })).not.toBeInTheDocument();
      expect(screen.queryByRole('button', { name: 'sandboxRecheck' })).not.toBeInTheDocument();
      expect(theSwitch()).toBeDisabled();
      // The installer's last three lines.
      expect(await screen.findByText(/two\s+three\s+导入沙箱镜像 python:slim \.\.\./, {}, soon)).toBeInTheDocument();

      expect(await screen.findByText('sandboxSetupDone', {}, { timeout: 9000 })).toBeInTheDocument();
      expect(screen.getByText('sandboxReady {"version":"29.10.1","image":"python:slim"}')).toBeInTheDocument();
      expect(theSwitch()).toBeEnabled();
      // Installing turns nothing on.
      expect(sandboxConfigApi.update).not.toHaveBeenCalled();
    }, 20000);

    it('says the service is restarting once Docker is in and the account has joined the group', async () => {
      const denied = { state: 'permission_denied' as const, version: null, detail: 'permission denied' };
      sandboxConfigApi.get.mockResolvedValueOnce(noDocker());
      sandboxConfigApi.startSetup.mockResolvedValue(noDocker({ setup: setup({ state: 'running' }) }));
      renderPreference();
      await screen.findByText('sandboxNotInstalledOneClick');
      sandboxConfigApi.get
        .mockResolvedValueOnce(noDocker({ engine: denied, setup: setup({ state: 'succeeded', restarting: true }) }))
        .mockResolvedValue(sandbox());

      await userEvent.click(installButton());

      expect(await screen.findByText('sandboxSetupRestarting', {}, soon)).toBeInTheDocument();
      expect(await screen.findByText('sandboxSetupDone', {}, soon)).toBeInTheDocument();
    }, 20000);

    it('stops waiting when the run ended and no restart follows, and shows what stands in the way', async () => {
      const denied = { state: 'permission_denied' as const, version: null, detail: 'permission denied' };
      sandboxConfigApi.get.mockResolvedValueOnce(noDocker());
      sandboxConfigApi.startSetup.mockResolvedValue(noDocker({ setup: setup({ state: 'running' }) }));
      renderPreference();
      await screen.findByText('sandboxNotInstalledOneClick');
      sandboxConfigApi.get.mockResolvedValue(noDocker({ engine: denied, setup: setup({ state: 'succeeded', restarting: false }) }));

      await userEvent.click(installButton());

      expect(await screen.findByText('sandboxPermissionDeniedOneClick {"account":"flocks"}', {}, soon)).toBeInTheDocument();
      expect(screen.queryByText('sandboxSetupRestarting')).not.toBeInTheDocument();
      expect(installButton()).toBeEnabled();
    }, 20000);

    it('is not done while the run is at it, though Docker answers already', async () => {
      // A service run by root reaches the daemon as soon as it is up: the image and the trial
      // container are still to come.
      const ready = { state: 'ready' as const, version: '29.9.3', detail: null };
      sandboxConfigApi.get.mockResolvedValueOnce(noDocker({ account: 'root', setup: setup({ restartsService: false }) }));
      sandboxConfigApi.startSetup.mockResolvedValue(noDocker({ setup: setup({ state: 'running' }) }));
      renderPreference();
      await screen.findByText('sandboxNotInstalledOneClick');
      let installed = false;
      sandboxConfigApi.get.mockImplementation(async () => (installed
        ? sandbox({ engine: ready, setup: setup({ available: false, state: 'succeeded' }) })
        : sandbox({ engine: ready, imageState: 'bundled', setup: setup({ available: false, state: 'running', detail: '导入沙箱镜像 python:slim ...' }) })));

      await userEvent.click(installButton());

      expect(await screen.findByText('导入沙箱镜像 python:slim ...', {}, soon)).toBeInTheDocument();
      // Two more asks, still at it: no word of being done, and the switch stays shut.
      await new Promise((resolve) => setTimeout(resolve, 4500));
      expect(screen.getByText('sandboxSetupRunning')).toBeInTheDocument();
      expect(screen.queryByText('sandboxSetupDone')).not.toBeInTheDocument();
      expect(theSwitch()).toBeDisabled();

      installed = true;
      expect(await screen.findByText('sandboxSetupDone', {}, soon)).toBeInTheDocument();
      expect(theSwitch()).toBeEnabled();
    }, 30000);

    it('says so when the run failed after Docker was up', async () => {
      const ready = { state: 'ready' as const, version: '29.9.3', detail: null };
      sandboxConfigApi.get.mockResolvedValueOnce(noDocker());
      sandboxConfigApi.startSetup.mockResolvedValue(noDocker({ setup: setup({ state: 'running' }) }));
      renderPreference();
      await screen.findByText('sandboxNotInstalledOneClick');
      sandboxConfigApi.get.mockResolvedValue(sandbox({
        engine: ready,
        imageState: 'missing',
        setup: setup({ available: false, state: 'failed', detail: '导入沙箱镜像 python:slim ...\n错误：镜像 python:slim 导入失败' }),
      }));

      await userEvent.click(installButton());

      expect((await screen.findAllByText('sandboxSetupFailed', {}, soon)).length).toBeGreaterThan(0);
      expect(screen.getAllByText(/错误：镜像 python:slim 导入失败/).length).toBeGreaterThan(0);
      expect(screen.queryByText('sandboxSetupDone')).not.toBeInTheDocument();
    }, 20000);

    it('follows the run when asking got no answer: the service may have restarted first', async () => {
      sandboxConfigApi.get.mockResolvedValueOnce(sandbox({
        engine: { state: 'permission_denied', version: null, detail: 'permission denied' },
        imageState: 'unknown',
        setup: setup(),
      }));
      sandboxConfigApi.startSetup.mockRejectedValue(new Error('Network Error'));
      renderPreference();
      await screen.findByText('sandboxPermissionDeniedOneClick {"account":"flocks"}');
      sandboxConfigApi.get.mockResolvedValue(sandbox());

      await userEvent.click(installButton());

      expect(await screen.findByText('sandboxSetupDone', {}, soon)).toBeInTheDocument();
      expect(screen.queryByText('sandboxSetupNotStarted')).not.toBeInTheDocument();
    }, 20000);

    it('shows what the installer said when it failed, and lets it be tried again', async () => {
      sandboxConfigApi.get.mockResolvedValueOnce(noDocker());
      sandboxConfigApi.startSetup.mockResolvedValue(noDocker({ setup: setup({ state: 'running' }) }));
      renderPreference();
      await screen.findByText('sandboxNotInstalledOneClick');
      sandboxConfigApi.get.mockResolvedValue(noDocker({
        setup: setup({ state: 'failed', detail: '安装自带的 Docker 29.9.3 ...\n错误：Docker 没有启动起来' }),
      }));

      await userEvent.click(installButton());

      // In the row, where it stays, and in the notice that it ended.
      expect((await screen.findAllByText('sandboxSetupFailed', {}, soon)).length).toBeGreaterThan(0);
      expect(screen.getByText(/安装自带的 Docker 29\.9\.3 \.\.\.\s+错误：Docker 没有启动起来/)).toBeInTheDocument();
      expect(installButton()).toBeEnabled();
      expect(theSwitch()).toBeDisabled();
    }, 20000);

    it('follows a run that was under way when the page was opened', async () => {
      sandboxConfigApi.get
        .mockResolvedValueOnce(noDocker({ setup: setup({ state: 'running', detail: '安装自带的 Docker 29.9.3 ...' }) }))
        .mockResolvedValue(sandbox());
      renderPreference();

      expect(await screen.findByText('sandboxSetupRunning')).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: 'sandboxSetupAction' })).not.toBeInTheDocument();
      expect(await screen.findByText('sandboxSetupDone', {}, soon)).toBeInTheDocument();
      expect(sandboxConfigApi.startSetup).not.toHaveBeenCalled();
    }, 20000);

    it('lets an account that Docker refuses onto it, saying the service restarts', async () => {
      sandboxConfigApi.get.mockResolvedValue(sandbox({
        engine: { state: 'permission_denied', version: null, detail: 'permission denied while trying to connect' },
        imageState: 'unknown',
        setup: setup(),
      }));
      sandboxConfigApi.startSetup.mockRejectedValue(backendError(409, { code: 'setup_unavailable', message: 'no helper' }));
      renderPreference();

      expect(await screen.findByText('sandboxPermissionDeniedOneClick {"account":"flocks"}')).toBeInTheDocument();
      await userEvent.click(installButton());

      // The server may have lost the means since the page was loaded: said so, and looked at again.
      expect(await screen.findByText('sandboxSetupNotStarted')).toBeInTheDocument();
      expect(screen.getByText('sandboxSetupUnavailable')).toBeInTheDocument();
      await waitFor(() => expect(sandboxConfigApi.get).toHaveBeenCalledTimes(2));
    });

    it('says plainly what a service run by root does: no group, no restart', async () => {
      confirm.mockReturnValue(false);
      sandboxConfigApi.get.mockResolvedValue(noDocker({ account: 'root', setup: setup({ restartsService: false }) }));
      renderPreference();
      await screen.findByText('sandboxNotInstalledOneClick');

      await userEvent.click(installButton());

      expect(confirm).toHaveBeenCalledWith(expect.stringContaining('sandboxSetupConfirm {"account":"root"}'));
    });
  });
});
