import { useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import i18n from '@/i18n';
import { authApi, type LocalUser } from '@/api/auth';
import { AuthContext, type AuthContextValue, type LoginOptions } from './authState';

/** How often, at most, the page tells the server the person is active. */
export const ACTIVITY_EVERY_MS = 60_000;

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [loading, setLoading] = useState(true);
  const [bootstrapped, setBootstrapped] = useState<boolean | null>(null);
  const [setupAllowed, setSetupAllowed] = useState(true);
  const [localSetupUrl, setLocalSetupUrl] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [user, setUser] = useState<LocalUser | null>(null);
  // Bumped whenever who is signed in is set (sign-in, sign-out, a refresh, an
  // expiry): a quiet check answered after that does not overwrite it.
  const generation = useRef(0);
  const setAccount = useCallback((next: LocalUser | null) => {
    generation.current += 1;
    setUser(next);
  }, []);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const status = await authApi.bootstrapStatus();
      setBootstrapped(status.bootstrapped);
      setSetupAllowed(status.setup_allowed !== false);
      setLocalSetupUrl(status.local_url ?? null);
      setError(null);
      if (!status.bootstrapped) {
        setAccount(null);
        return;
      }
      try {
        const me = await authApi.me();
        setAccount(me);
      } catch (err: any) {
        if (err?.response?.status === 401) {
          setAccount(null);
          return;
        }
        setAccount(null);
        setError(
          err?.response?.data?.message ||
            err?.response?.data?.detail ||
            err?.message ||
            i18n.t('auth:error.defaultMeError'),
        );
      }
    } catch (err: any) {
      setBootstrapped(null);
      setAccount(null);
      setError(
        err?.response?.data?.message ||
          err?.response?.data?.detail ||
          err?.message ||
          i18n.t('auth:error.defaultBackendError'),
      );
    } finally {
      setLoading(false);
    }
  }, [setAccount]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  // What the person does on the page (not what it fetches by itself) keeps the
  // session from timing out idle: the first thing they do is noted at once,
  // then at most one note every ACTIVITY_EVERY_MS, the last of a burst noted
  // when its minute is up. A note whose timer ran late (a paused tab, a
  // sleeping machine) is dropped rather than sent as if just now. A page
  // nobody touches sends nothing. Kept per account, not per profile refresh.
  const signedInAs = user?.id ?? null;
  useEffect(() => {
    if (!signedInAs) return undefined;
    let last = 0;
    let lastActivity = 0;
    let pending: number | undefined;
    const note = () => {
      last = Date.now();
      pending = undefined;
      void authApi.recordActivity().catch(() => undefined);
    };
    const noteLate = () => {
      if (Date.now() - lastActivity > ACTIVITY_EVERY_MS) {
        pending = undefined;
        return;
      }
      note();
    };
    const onActivity = () => {
      lastActivity = Date.now();
      const since = lastActivity - last;
      if (since >= ACTIVITY_EVERY_MS) {
        window.clearTimeout(pending);
        note();
      } else if (pending === undefined) {
        pending = window.setTimeout(noteLate, ACTIVITY_EVERY_MS - since);
      }
    };
    const events = ['pointerdown', 'keydown', 'wheel', 'touchstart'] as const;
    for (const name of events) window.addEventListener(name, onActivity, { capture: true, passive: true });
    return () => {
      window.clearTimeout(pending);
      for (const name of events) window.removeEventListener(name, onActivity, { capture: true });
    };
  }, [signedInAs]);

  // A long-lived connection ended with its session (or the account changed):
  // ask quietly who is signed in now, and take the answer only if nobody has
  // signed in or out since it was asked (a 401 here is this check's own, not
  // the page's: it does not raise flocks:auth-expired).
  useEffect(() => {
    let asking: AbortController | null = null;
    const onSessionCheck = () => {
      asking?.abort();
      const controller = new AbortController();
      asking = controller;
      const asked = generation.current;
      // Only the latest check's answer counts, and only while nobody signed in or out since.
      const current = () => asking === controller && !controller.signal.aborted && generation.current === asked;
      authApi.me({ quiet: true, signal: controller.signal })
        .then((me) => {
          if (current()) setUser(me);
        })
        .catch((err: any) => {
          if (current() && err?.response?.status === 401) setAccount(null);
        });
    };
    window.addEventListener('flocks:session-check', onSessionCheck);
    return () => {
      asking?.abort();
      window.removeEventListener('flocks:session-check', onSessionCheck);
    };
  }, [setAccount]);

  useEffect(() => {
    const onAuthExpired = () => {
      setError(null);
      setAccount(null);
    };
    window.addEventListener('flocks:auth-expired', onAuthExpired);
    return () => window.removeEventListener('flocks:auth-expired', onAuthExpired);
  }, [setAccount]);

  const loginWith = useCallback(async (signIn: () => Promise<LocalUser>) => {
    const me = await signIn();
    setBootstrapped(true);
    setError(null);
    setAccount(me);
  }, [setAccount]);

  const login = useCallback(
    (username: string, password: string, options?: LoginOptions) => loginWith(() => authApi.login({
      username,
      password,
      ...(options?.replaceOldestSession
        ? { replace_oldest_session: true, sessions_to_end: options.sessionsToEnd ?? 1 }
        : {}),
    })),
    [loginWith],
  );

  const bootstrapAdmin = useCallback(async (username: string, password: string) => {
    const me = await authApi.bootstrapAdmin({ username, password });
    setBootstrapped(true);
    setError(null);
    setAccount(me);
  }, [setAccount]);

  const logout = useCallback(async () => {
    await authApi.logout();
    setError(null);
    setAccount(null);
  }, [setAccount]);

  const changePassword = useCallback(async (currentPassword: string, newPassword: string) => {
    await authApi.changePassword({
      current_password: currentPassword,
      new_password: newPassword,
    });
    await refresh();
  }, [refresh]);

  const value = useMemo<AuthContextValue>(() => ({
    loading,
    bootstrapped,
    setupAllowed,
    localSetupUrl,
    error,
    user,
    refresh,
    login,
    loginWith,
    bootstrapAdmin,
    logout,
    changePassword,
  }), [loading, bootstrapped, setupAllowed, localSetupUrl, error, user, refresh, login, loginWith, bootstrapAdmin, logout, changePassword]);

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error('useAuth must be used within AuthProvider');
  }
  return ctx;
}
