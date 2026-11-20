import { createContext, useContext } from 'react';
import type { LocalUser } from '@/api/auth';

// Kept apart from AuthContext.tsx (which pulls in i18n) so shared widgets can
// read the signed-in account without loading the provider's dependencies.

/** What a sign-in asks for beyond its credentials. */
export interface LoginOptions {
  /** End the account's oldest session to make room: the account was at its session limit. */
  replaceOldestSession?: boolean;
  /** How many of the oldest sessions the person agreed to end (the number the refusal named). */
  sessionsToEnd?: number;
}

export interface AuthContextValue {
  loading: boolean;
  bootstrapped: boolean | null;
  /** False when this browser is not on the server's machine: the first administrator is created there. */
  setupAllowed: boolean;
  /** Where a browser on the server's machine opens the page, when loopback reaches it. */
  localSetupUrl: string | null;
  error: string | null;
  user: LocalUser | null;
  refresh: () => Promise<void>;
  login: (username: string, password: string, options?: LoginOptions) => Promise<void>;
  /** Sign in another way (an extension's login method): `signIn` resolves to the signed-in account. */
  loginWith: (signIn: () => Promise<LocalUser>) => Promise<void>;
  bootstrapAdmin: (username: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  changePassword: (currentPassword: string, newPassword: string) => Promise<void>;
}

export const AuthContext = createContext<AuthContextValue | null>(null);

/** Auth state when rendered under AuthProvider, otherwise null (tests, isolated widgets). */
export function useOptionalAuth(): AuthContextValue | null {
  return useContext(AuthContext);
}
