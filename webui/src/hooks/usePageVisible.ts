import { useContext, useEffect, useRef, useSyncExternalStore } from 'react';

import { PaneActiveContext } from '@/components/layout/PaneActiveContext';

function subscribeVisibility(onChange: () => void): () => void {
  document.addEventListener('visibilitychange', onChange);
  return () => document.removeEventListener('visibilitychange', onChange);
}

function isDocumentVisible(): boolean {
  return document.visibilityState !== 'hidden';
}

/**
 * Whether a component is on screen: its KeepAlive pane is the active one and
 * the browser tab is not hidden. Pages left open in other panes, and every
 * pane of a background tab, stay mounted; their polling should not run.
 */
export function usePageVisible(): boolean {
  const paneActive = useContext(PaneActiveContext);
  const documentVisible = useSyncExternalStore(subscribeVisibility, isDocumentVisible, () => true);
  return paneActive && documentVisible;
}

/**
 * `setInterval(callback, intervalMs)` that runs only while the page is on
 * screen (see usePageVisible). Coming back on screen runs the callback once
 * right away, so what was missed while hidden shows up without waiting a full
 * interval. A falsy interval or `enabled: false` stops it.
 */
export function useVisibleInterval(
  callback: () => void,
  intervalMs: number | null | undefined,
  { enabled = true }: { enabled?: boolean } = {},
): void {
  const visible = usePageVisible();
  const callbackRef = useRef(callback);
  const missedRef = useRef(false);

  useEffect(() => {
    callbackRef.current = callback;
  });

  useEffect(() => {
    if (!intervalMs || !enabled) {
      missedRef.current = false;
      return undefined;
    }
    if (!visible) {
      missedRef.current = true;
      return undefined;
    }
    if (missedRef.current) {
      missedRef.current = false;
      callbackRef.current();
    }
    const id = window.setInterval(() => callbackRef.current(), intervalMs);
    return () => window.clearInterval(id);
  }, [enabled, intervalMs, visible]);
}
