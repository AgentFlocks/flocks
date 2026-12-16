import { useCallback, useState } from 'react';

export type PluginViewMode = 'cards' | 'list';
const storageKey = (key: string) => `flocks:plugin-view:${key}`;

// A list view needs a desktop-wide table; on a phone the cards read better unless
// the user picked the list themselves.
function phoneDefault(fallback: PluginViewMode): PluginViewMode {
  try {
    return window.matchMedia?.('(max-width: 767px)').matches ? 'cards' : fallback;
  } catch {
    return fallback;
  }
}

/** The view the user picked for this page, or null while they have not picked one. */
function readPicked(key: string): PluginViewMode | null {
  try {
    const value = window.localStorage.getItem(storageKey(key));
    return value === 'cards' || value === 'list' ? value : null;
  } catch {
    return null;
  }
}

/**
 * Browser-only presentation preference. Never stores group definitions or membership.
 * Until the user picks a view the page's default holds, even one that changes after the
 * first render (the skills page leads with cards once it knows the plugin rules are on).
 */
export function usePluginViewMode(key: string, defaultMode: PluginViewMode): readonly [PluginViewMode, (mode: PluginViewMode) => void] {
  const [state, setState] = useState(() => ({ key, picked: readPicked(key) }));
  const picked = state.key === key ? state.picked : readPicked(key);
  // Reset during render, not in a persistence effect that could copy an old tab's mode.
  if (state.key !== key) setState({ key, picked });

  const setMode = useCallback((next: PluginViewMode) => {
    setState({ key, picked: next });
    try {
      window.localStorage.setItem(storageKey(key), next);
    } catch {
      // Private browsing / storage quotas must not prevent changing the view.
    }
  }, [key]);

  return [picked ?? phoneDefault(defaultMode), setMode] as const;
}
