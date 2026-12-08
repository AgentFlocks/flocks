import { useEffect, useRef } from 'react';
import { webuiContractPagesAPI } from '@/api/webuiContractPages';

type Notify = () => void;

// The server remembers, per account, which versions of a page's server code a
// user has met, and answers `updated` once per new version. The host only has
// to say it on the page it is about. An answer can come back after its host
// left the page (another page in the same pane, a hidden keep-alive pane, a
// development re-run of the effect): it goes to whichever host shows that page
// now, or is kept with its version until the page is in view again, and said
// then only if that version is still the one running.
const showing = new Map<string, Notify>();
const waiting = new Map<string, string>();

function noticeKey(userKey: string, pageId: string): string {
  return `${userKey}\u0000${pageId}`;
}

/** Forget notices kept for hosts that come later (tests). */
export function resetServerCodeNotices(): void {
  showing.clear();
  waiting.clear();
}

/**
 * Each time a page is opened, reloaded or brought back into view, asks the
 * server whether its server code changed since this user last saw it, and
 * calls `notify` at most once for that check. A failed check is dropped: the
 * page works the same without it.
 */
export function usePageServerCodeNotice(
  pageId: string | undefined,
  userKey: string | undefined,
  visible: boolean,
  notify: Notify,
): void {
  const notifyRef = useRef(notify);
  notifyRef.current = notify;

  useEffect(() => {
    if (!pageId || !userKey || !visible) return;
    const key = noticeKey(userKey, pageId);
    const show: Notify = () => notifyRef.current();
    showing.set(key, show);

    let current = true;
    void Promise.resolve()
      .then(() => webuiContractPagesAPI.markServerCodeSeen(pageId))
      .then((response) => {
        const data = response.data;
        if (current) {
          // News from this check, or a notice kept while the page was out of
          // view whose version is still the one running: one notice either way.
          const kept = waiting.get(key);
          waiting.delete(key);
          if (data?.updated === true || (kept !== undefined && kept === data?.codeSha256)) show();
          return;
        }
        if (data?.updated !== true) return;
        const host = showing.get(key);
        if (host) host();
        else if (typeof data.codeSha256 === 'string') waiting.set(key, data.codeSha256);
      })
      .catch(() => undefined);

    return () => {
      current = false;
      if (showing.get(key) === show) showing.delete(key);
    };
  }, [pageId, userKey, visible]);
}
