import { useEffect, useReducer } from 'react';
import { pluginAccessAPI, type PluginAccessStatus } from '@/api/pluginAccess';
// The light auth module: capability pages use this hook without loading the provider (and i18n).
import { useOptionalAuth } from '@/contexts/authState';

/** Fired after anything that may change the status (a share, a decision): every user of the hook reloads it. */
export const PLUGIN_ACCESS_CHANGED_EVENT = 'flocks:plugin-access-changed';

const DISABLED: PluginAccessStatus = { enabled: false, isAdmin: false, pending: 0 };

// One answer shared by every component that asks (header bell, hub, settings),
// for the account it was asked for: another sign-in asks again.
let current: PluginAccessStatus | null = null;
let currentFor: string | null = null;
let loading: Promise<void> | null = null;
let loadingFor: string | null = null;
const listeners = new Set<() => void>();

function load(account: string): Promise<void> {
  if (loading && loadingFor === account) return loading;
  loadingFor = account;
  const run = pluginAccessAPI.status()
    .then((res) => (res.data && typeof res.data === 'object' && res.data.enabled === true ? res.data : { ...DISABLED, isAdmin: Boolean(res.data?.isAdmin) }))
    // An install without the rules, a server without the route: no rules to show.
    .catch(() => DISABLED)
    .then((status) => {
      if (loadingFor !== account) return; // a later sign-in asked again
      current = status;
      currentFor = account;
    })
    .finally(() => {
      if (loading === run) loading = null;
      listeners.forEach((listener) => listener());
    });
  loading = run;
  return run;
}

/** Reload the status for everyone using it (after a change the page made). */
export function notifyPluginAccessChanged(): void {
  window.dispatchEvent(new Event(PLUGIN_ACCESS_CHANGED_EVENT));
}

/** Test hook: forget the shared answer. */
export function resetPluginAccessStatusForTests(): void {
  current = null;
  currentFor = null;
  loading = null;
  loadingFor = null;
}

/**
 * Whether the plugin rules are on for this install, and what waits for the user.
 * ``null`` until the first answer for the signed-in account; a failed request,
 * or no one signed in, counts as "not on".  ``pollMs`` re-asks on an interval (the header bell).
 */
export function usePluginAccessStatus(pollMs?: number): PluginAccessStatus | null {
  const account = useOptionalAuth()?.user?.id ?? '';
  const [, rerender] = useReducer((n: number) => n + 1, 0);

  useEffect(() => {
    listeners.add(rerender);
    if (account && currentFor !== account) void load(account);
    const onChange = () => { if (account) void load(account); };
    window.addEventListener(PLUGIN_ACCESS_CHANGED_EVENT, onChange);
    const timer = pollMs && account ? window.setInterval(() => {
      if (document.visibilityState === 'visible') void load(account);
    }, pollMs) : undefined;
    return () => {
      listeners.delete(rerender);
      window.removeEventListener(PLUGIN_ACCESS_CHANGED_EVENT, onChange);
      if (timer) window.clearInterval(timer);
    };
  }, [account, pollMs]);

  // No one signed in: nothing to ask, so the rules are not on for this screen.
  if (!account) return DISABLED;
  return currentFor === account ? current : null;
}
