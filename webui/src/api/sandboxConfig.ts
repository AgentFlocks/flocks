import client from './client';

export type SandboxEngineState =
  | 'ready'
  | 'not_installed'
  | 'not_running'
  | 'permission_denied'
  | 'not_responding'
  | 'error';

export type SandboxImageState = 'ready' | 'bundled' | 'missing' | 'unknown';

export type SandboxSetupState = 'idle' | 'running' | 'succeeded' | 'failed';

/** Installing the packaged Docker from this page. */
export interface SandboxSetup {
  /** The server can have it installed, and this is a state the install mends. */
  available: boolean;
  state: SandboxSetupState;
  /** The installer's last lines, or why it did not run. */
  detail: string | null;
  /** The service is restarted at the end (its account has to join the docker group). */
  restartsService: boolean;
  /** The run that succeeded ends in that restart: Docker answers once the service is back. */
  restarting?: boolean;
}

export interface SandboxConfig {
  /** `sandbox.mode` is on: tools run in a Docker container. */
  enabled: boolean;
  /** Whether to show this preference. Omitted by earlier servers. */
  visible?: boolean;
  /** Whether this server's Docker can run the sandbox, and Docker's own line when it cannot. */
  engine: {
    state: SandboxEngineState;
    version: string | null;
    detail: string | null;
  };
  image: string;
  /** `bundled`: not in Docker yet, but the offline package carries it. */
  imageState: SandboxImageState;
  /** The install carries Docker and the image (an offline package). */
  bundleAvailable: boolean;
  /** How an administrator installs the Docker the package carries; null when it carries none. */
  installCommand: string | null;
  /** How Docker is started on this server when it is installed and not running; null where no one command does it. */
  startCommand: string | null;
  /** The account the service runs as: the one that needs access to Docker. */
  account: string | null;
  /** Absent from a server that cannot install Docker from the page at all. */
  setup?: SandboxSetup;
}

// Turning it on loads (or pulls) the image and runs one container first.
const ENABLE_TIMEOUT_MS = 330_000;

export const sandboxConfigApi = {
  async get(): Promise<SandboxConfig> {
    const response = await client.get<SandboxConfig>('/api/config/sandbox');
    return response.data;
  },

  async update(enabled: boolean): Promise<SandboxConfig> {
    const response = await client.patch<SandboxConfig>(
      '/api/config/sandbox',
      { enabled },
      { timeout: ENABLE_TIMEOUT_MS },
    );
    return response.data;
  },

  /** Asks for the install; it runs on after the answer, and `get` follows it. */
  async startSetup(): Promise<SandboxConfig> {
    const response = await client.post<SandboxConfig>('/api/config/sandbox/setup');
    return response.data;
  },
};
