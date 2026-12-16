import client from './client';

export interface BootstrapStatus {
  bootstrapped: boolean;
  /** Whether this browser may create the first administrator (only one on the server's own machine). */
  setup_allowed?: boolean;
  /** Where a browser on that machine reaches the service, when loopback reaches it. */
  local_url?: string | null;
}

export interface LocalUser {
  id: string;
  username: string;
  role: 'admin' | 'member';
  status: 'active' | 'disabled';
  must_reset_password: boolean;
  /** Why the password must be changed first: temporary, first_login, expired (null: not said). */
  password_change_reason?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  last_login_at?: string | null;
}

/** What a new password must be (an account backend's policy, or the runtime's eight characters). */
export interface PasswordRules {
  min_length: number;
  require_lower: boolean;
  require_digit: boolean;
  require_upper: boolean;
  require_special: boolean;
}

export const DEFAULT_PASSWORD_RULES: PasswordRules = {
  min_length: 8,
  require_lower: false,
  require_digit: false,
  require_upper: false,
  require_special: false,
};

/** What `password` lacks under `rules`: the classes it misses (in the rules' order), and whether it is too short. */
export function passwordShortfall(password: string, rules: PasswordRules): { missing: Array<'lower' | 'digit' | 'upper' | 'special'>; short: boolean } {
  const has = {
    lower: /\p{Ll}/u.test(password),
    digit: /\p{Nd}/u.test(password),
    upper: /\p{Lu}/u.test(password),
    // Neither a letter, a number nor white space (Unicode's White_Space, as the
    // server reads it): punctuation and symbols of any script.
    special: /[^\p{L}\p{N}\p{White_Space}]/u.test(password),
  };
  const wanted: Array<['lower' | 'digit' | 'upper' | 'special', boolean]> = [
    ['lower', rules.require_lower], ['digit', rules.require_digit], ['upper', rules.require_upper], ['special', rules.require_special],
  ];
  return {
    missing: wanted.filter(([name, want]) => want && !has[name]).map(([name]) => name),
    short: [...password].length < rules.min_length,
  };
}

export interface ResetPasswordResult {
  success: boolean;
  temporary_password?: string | null;
  must_reset_password: boolean;
}

export interface ConsoleLoginStartResult {
  console_login_id: string;
  passport_login_url: string;
}

export interface ConsoleLoginFinishResult {
  console_login_id: string;
  logged_in: boolean;
  account_name?: string | null;
  updated_at?: string | null;
}

/** Whether this install reaches Console now (flocks.console.connectivity): what the licence pages offer. */
export interface ConsoleConnectivity {
  /** A Console address is set at all. */
  configured: boolean;
  /** Console answered just now (or within half a minute). */
  online: boolean;
  console_host: string;
  checked_at: string;
}

export interface ConsoleLoginSessionStatus {
  logged_in: boolean;
  console_login_id?: string | null;
  account_name?: string | null;
  updated_at?: string | null;
}

export const authApi = {
  bootstrapStatus: async (): Promise<BootstrapStatus> => {
    const response = await client.get('/api/auth/bootstrap-status');
    return response.data;
  },

  bootstrapAdmin: async (payload: { username: string; password: string }): Promise<LocalUser> => {
    const response = await client.post('/api/auth/bootstrap-admin', payload);
    return response.data;
  },

  /**
   * `replace_oldest_session`: the person agreed to end the account's oldest sessions (it was at its
   * limit), `sessions_to_end` of them (the number the refusal named).
   */
  login: async (payload: {
    username: string;
    password: string;
    replace_oldest_session?: boolean;
    sessions_to_end?: number;
  }): Promise<LocalUser> => {
    const response = await client.post('/api/auth/login', payload);
    return response.data;
  },

  /**
   * The rules a new password follows. Asked quietly: its 401 (a session gone
   * meanwhile) is the page's own to handle, not a sign-out of whoever is
   * signed in by the time it answers; `signal` withdraws the question.
   */
  passwordRules: async (options?: { signal?: AbortSignal }): Promise<PasswordRules> => {
    const response = await client.get('/api/auth/password-rules', {
      quietAuth: true,
      ...(options?.signal ? { signal: options.signal } : {}),
    });
    return { ...DEFAULT_PASSWORD_RULES, ...response.data };
  },

  /** `quiet`: a 401 is the caller's to handle (no flocks:auth-expired); `signal` withdraws the question. */
  me: async (options?: { quiet?: boolean; signal?: AbortSignal }): Promise<LocalUser> => {
    const response = await client.get('/api/auth/me', {
      ...(options?.quiet ? { quietAuth: true } : {}),
      ...(options?.signal ? { signal: options.signal } : {}),
    });
    return response.data;
  },

  logout: async (): Promise<void> => {
    await client.post('/api/auth/logout');
  },

  /** The person did something on the page: what an idle timeout counts from. */
  recordActivity: async (): Promise<void> => {
    await client.post('/api/auth/activity');
  },

  /** `signal` withdraws the request (a page left before its answer). */
  changePassword: async (
    payload: { current_password: string; new_password: string },
    options?: { signal?: AbortSignal },
  ): Promise<void> => {
    await client.post('/api/auth/change-password', payload, options?.signal ? { signal: options.signal } : undefined);
  },

  resetPassword: async (currentPassword: string): Promise<ResetPasswordResult> => {
    const response = await client.post('/api/auth/reset-password', { current_password: currentPassword });
    return response.data;
  },

  startConsoleLogin: async (returnTo: string): Promise<ConsoleLoginStartResult> => {
    const response = await client.get('/api/auth/console-login/start', {
      params: { return_to: returnTo },
    });
    return response.data;
  },

  finishConsoleLogin: async (
    consoleLoginId: string,
    state?: string,
    passportUid?: string,
  ): Promise<ConsoleLoginFinishResult> => {
    const response = await client.post('/api/auth/console-login/finish', {
      console_login_id: consoleLoginId,
      ...(state ? { state } : {}),
      ...(passportUid ? { passport_uid: passportUid } : {}),
    });
    return response.data;
  },

  consoleLoginSession: async (): Promise<ConsoleLoginSessionStatus> => {
    const response = await client.get('/api/auth/console-login/session');
    return response.data;
  },

  logoutConsoleLogin: async (): Promise<void> => {
    await client.post('/api/auth/console-login/logout');
  },

  /** Whether Console can be reached from here; `refresh` asks it now rather than from the last half minute. */
  consoleConnectivity: async (refresh = false): Promise<ConsoleConnectivity> => {
    const response = await client.get('/api/auth/console-login/connectivity', {
      params: refresh ? { refresh: true } : undefined,
    });
    return response.data;
  },
};
