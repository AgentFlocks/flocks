import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import SandboxPreference from './SandboxPreference';
import { ToastProvider } from '@/components/common/Toast';
import { backendError } from '@/test/helpers';
import type { SandboxConfig } from '@/api/sandboxConfig';

const { sandboxConfigApi, copyText } = vi.hoisted(() => ({
  sandboxConfigApi: { get: vi.fn(), update: vi.fn() },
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

describe('SandboxPreference', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    copyText.mockResolvedValue(undefined);
  });

  it('shows that Docker and the image are ready and turns sandbox mode on', async () => {
    sandboxConfigApi.get.mockResolvedValue(sandbox());
    sandboxConfigApi.update.mockResolvedValue(sandbox({ enabled: true }));
    renderPreference();

    // Not usable until the server has answered.
    expect(theSwitch()).toBeDisabled();
    expect(screen.getByText('sandboxChecking')).toBeInTheDocument();

    expect(await screen.findByText('sandboxReady {"version":"29.10.1","image":"python:slim"}')).toBeInTheDocument();
    expect(theSwitch()).toBeEnabled();
    expect(theSwitch()).toHaveAttribute('aria-checked', 'false');

    await userEvent.click(theSwitch());

    await waitFor(() => expect(theSwitch()).toHaveAttribute('aria-checked', 'true'));
    expect(sandboxConfigApi.update).toHaveBeenCalledWith(true);
    expect(await screen.findByText('sandboxEnabled')).toBeInTheDocument();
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
    expect(theSwitch()).toBeDisabled();

    await userEvent.click(screen.getByRole('button', { name: 'sandboxRecheck' }));

    expect(await screen.findByText('sandboxReady {"version":"29.10.1","image":"python:slim"}')).toBeInTheDocument();
    expect(theSwitch()).toBeEnabled();
  });
});
