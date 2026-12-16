import { useState, useEffect, useLayoutEffect, useCallback, useRef } from 'react';
import { sessionApi } from '@/api/session';
import client from '@/api/client';
import type { Session, Message } from '@/types';
import { useOptionalAuth } from '@/contexts/authState';
import { noteChange, requestClock, shareRequest } from '@/utils/sharedRequest';

const VISIBLE_CATEGORIES = new Set(['user', 'workflow', 'entity-config']);
const ABORTED_TOOL_ERROR = 'Tool execution was interrupted';
const SESSION_LIST_PAGE_SIZE = 100;
// The server's bounds for one grouped request.
const GROUPED_MAX_PROJECTS = 512;
const GROUPED_MAX_LIMIT = 10000;
// The session page mounts a moment after the sidebar and asks the same question.
const FIRST_LOAD_SHARE_MS = 3000;
const SESSION_LIST_TOPIC = 'session-list';

/**
 * A session list may have changed (an event arrived, or this tab changed one):
 * no list request started before `at` is shared from then on.
 */
export function noteSessionListChange(at?: number): void {
  noteChange(SESSION_LIST_TOPIC, at);
}

/**
 * First page per project in the history sidebar. The session page asks for
 * the same page, so the two share one request instead of reading twice.
 */
export const SESSION_HISTORY_PAGE_SIZE = 20;

/** A project's sessions as a whole, reported with its first page. */
export interface SessionGroupStats {
  total: number;
  lastActivityAt: number | null;
}

function finalizeStoppedMessageParts(parts: Message['parts'], stoppedAt = Date.now()): Message['parts'] {
  return parts.map((part) => {
    if (
      (part.type !== 'tool' && part.type !== 'toolCall')
      || part.state?.status !== 'running'
    ) {
      return part;
    }

    const nextTime = part.state.time
      ? { ...part.state.time, end: part.state.time.end ?? stoppedAt }
      : undefined;

    return {
      ...part,
      state: {
        ...part.state,
        status: 'error',
        error: part.state.error || ABORTED_TOOL_ERROR,
        ...(nextTime ? { time: nextTime } : {}),
      },
    };
  });
}

function normalizeMessageOrder(messages: Message[]): Message[] {
  const messageIds = new Set(messages.map((message) => message.id));
  const assistantChildrenByParent = new Map<string, Message[]>();
  const childIds = new Set<string>();

  messages.forEach((message) => {
    if (message.role !== 'assistant' || !message.parentID || !messageIds.has(message.parentID)) {
      return;
    }
    childIds.add(message.id);
    const siblings = assistantChildrenByParent.get(message.parentID) ?? [];
    siblings.push(message);
    assistantChildrenByParent.set(message.parentID, siblings);
  });

  const ordered: Message[] = [];
  const pushed = new Set<string>();

  messages.forEach((message) => {
    if (childIds.has(message.id)) return;
    if (!pushed.has(message.id)) {
      ordered.push(message);
      pushed.add(message.id);
    }

    const children = assistantChildrenByParent.get(message.id) ?? [];
    children.forEach((child) => {
      if (pushed.has(child.id)) return;
      ordered.push(child);
      pushed.add(child.id);
    });
  });

  return ordered;
}

function mergeFetchedMessages(prev: Message[], fetched: Message[]): Message[] {
  const previousById = new Map(prev.map((message) => [message.id, message]));

  return normalizeMessageOrder(fetched.map((message) => {
    const existing = previousById.get(message.id);
    if (!existing) return message;

    // Aborted assistant replies may never be fully persisted by the backend.
    // Keep the richer local snapshot so partial streamed text/tool state doesn't
    // disappear or regress on a later refetch.
    if (existing.finish === 'stop' && !message.finish) {
      return {
        ...message,
        parts: existing.parts,
        finish: existing.finish,
        compacted: message.compacted ?? existing.compacted,
      };
    }

    return message;
  }));
}

function mergeCompleteFetchedMessages(
  prev: Message[],
  fetched: Message[],
  provisionalMessageIds: Set<string>,
  protectedMessageIds: Set<string>,
): Message[] {
  const fetchedIds = new Set(fetched.map((message) => message.id));
  const previousById = new Map(prev.map((message) => [message.id, message]));
  const mergedFetched = mergeFetchedMessages(prev, fetched);
  const protectedFetched = mergedFetched.map((message) => (
    protectedMessageIds.has(message.id)
      ? previousById.get(message.id) ?? message
      : message
  ));
  const retainedLocal = prev.filter(
    (message) => (
      !fetchedIds.has(message.id)
      && (
        provisionalMessageIds.has(message.id)
        || protectedMessageIds.has(message.id)
      )
    ),
  );
  return normalizeMessageOrder([...protectedFetched, ...retainedLocal]);
}

function transformMessageResponse(data: any): Message[] {
  const items = Array.isArray(data) ? data : (data?.items ?? []);
  return items.map((msg: any) => ({
    id: msg.info.id,
    sessionID: msg.info.sessionID,
    role: msg.info.role,
    parts: msg.parts || [],
    parentID: msg.info.parentID,
    agent: msg.info.agent,
    model: msg.info.model,
    modelID: msg.info.modelID,
    providerID: msg.info.providerID,
    cost: msg.info.cost,
    tokens: msg.info.tokens,
    timestamp: msg.info.time?.created || Date.now(),
    finish: msg.info.finish || null,
    error: msg.info.error || null,
    compacted: msg.info.compacted || null,
  }));
}

function markMeasure(name: string, startMark: string) {
  if (typeof performance === 'undefined') return;
  try {
    performance.measure(name, startMark);
  } catch {
    // Ignore environments where the mark was cleared or performance is mocked.
  }
}

function mergeSessionListWithOptimistic(fetched: Session[], optimistic: Map<string, Session>): Session[] {
  if (optimistic.size === 0) return fetched;
  const fetchedIds = new Set(fetched.map(session => session.id));
  const optimisticRows = Array.from(optimistic.values()).filter(session => !fetchedIds.has(session.id));
  return [...optimisticRows, ...fetched];
}

function appendSessionList(prev: Session[], fetched: Session[]): Session[] {
  const existingIds = new Set(prev.map(session => session.id));
  return [...prev, ...fetched.filter(session => !existingIds.has(session.id))];
}

/**
 * Pure reducer for updating a message part in the messages list.
 * Exported for unit testing.
 */
export function applyMessagePartUpdate(
  prev: Message[],
  partInfo: any,
  delta?: string,
): Message[] {
  const messageIndex = prev.findIndex(m => m.id === partInfo.messageID);

  if (messageIndex < 0) {
    // Message metadata can arrive after part updates over SSE. Keep the part
    // attached to its own messageID instead of borrowing a nearby assistant,
    // otherwise chunks from a new turn can render inside the previous reply.
    return [...prev, {
      id: partInfo.messageID,
      sessionID: partInfo.sessionID,
      role: 'assistant' as const,
      parts: [partInfo],
      timestamp: Date.now(),
    }];
  }

  // Message exists — update its parts
  const updated = [...prev];
  const message = { ...updated[messageIndex] };
  const parts = [...(message.parts || [])];

  const partIndex = parts.findIndex((p: any) => p.id === partInfo.id);

  if (partIndex < 0) {
    for (let j = parts.length - 1; j >= 0; j--) {
      if (String(parts[j].id).startsWith('temp-')) {
        parts.splice(j, 1);
      }
    }
    parts.push(partInfo);
  } else {
    if (delta && (partInfo.type === 'text' || partInfo.type === 'reasoning' || partInfo.type === 'thinking')) {
      const existingPart = parts[partIndex];
      parts[partIndex] = {
        ...existingPart,
        ...partInfo,
        text: partInfo.text,
      };
    } else {
      parts[partIndex] = partInfo;
    }
  }

  message.parts = parts;
  updated[messageIndex] = message;
  return updated;
}

type UseSessionsOptions = {
  projectIds?: string[];
  pageSize?: number;
  loadMorePageSize?: number;
  enabled?: boolean;
};

function sessionEffectiveProjectId(session: Session): string {
  return session.effectiveProjectID || session.projectID;
}

export function useSessions(search = '', options?: UseSessionsOptions) {
  const [sessions, setSessions] = useState<Session[]>([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [hasMore, setHasMore] = useState(false);
  const [hasMoreByProject, setHasMoreByProject] = useState<Record<string, boolean>>({});
  const [statsByProject, setStatsByProject] = useState<Record<string, SessionGroupStats>>({});
  const [loadingMoreProjectIds, setLoadingMoreProjectIds] = useState<Set<string>>(new Set());
  const [error, setError] = useState<string | null>(null);
  // Track whether the initial fetch has completed — refetches should be silent
  const initializedRef = useRef(false);
  const sessionsRef = useRef<Session[]>([]);
  const hasLoadedOnceRef = useRef(false);
  const replaceRequestSeqRef = useRef(0);
  const appendRequestSeqByProjectRef = useRef<Map<string, number>>(new Map());
  const activeAppendProjectsRef = useRef<Set<string>>(new Set());
  const optimisticSessionsRef = useRef<Map<string, Session>>(new Map());
  const loadedQueryKeyRef = useRef<string | null>(null);
  const projectIdsKey = options?.projectIds === undefined
    ? null
    : [...options.projectIds].sort().join('\u0000');
  const pageSize = options?.pageSize ?? SESSION_LIST_PAGE_SIZE;
  const loadMorePageSize = options?.loadMorePageSize ?? pageSize;
  const enabled = options?.enabled ?? true;
  // Shared answers are per account: another account's list never reaches this one.
  const shareScope = useOptionalAuth()?.user?.id ?? '';
  const queryKey = `${projectIdsKey ?? '*'}\u0001${pageSize}\u0001${search.trim()}`;
  useEffect(() => {
    sessionsRef.current = sessions;
  }, [sessions]);

  /**
   * `firstLoad` is this list's own load of a new query. `freshAfter` (a
   * `requestClock()` time) lets a refresh use an identical list request another
   * view started after it, running or answered; without it a refresh always
   * sends its own, which cannot predate a change the caller just made.
   */
  const fetchSessions = useCallback(async (fetchOptions?: {
    append?: boolean;
    projectId?: string;
    freshAfter?: number;
    firstLoad?: boolean;
  }) => {
    if (!enabled) return;
    const append = Boolean(fetchOptions?.append);
    if (!append && !fetchOptions?.firstLoad && fetchOptions?.freshAfter === undefined) {
      // A refresh of the caller's own making: other views must not reuse what came before it.
      noteSessionListChange();
    }
    const appendProjectKey = fetchOptions?.projectId ?? '*';
    const replaceRequestSeq = append
      ? replaceRequestSeqRef.current
      : ++replaceRequestSeqRef.current;
    const appendRequestSeq = append
      ? (appendRequestSeqByProjectRef.current.get(appendProjectKey) ?? 0) + 1
      : 0;
    if (append) {
      appendRequestSeqByProjectRef.current.set(appendProjectKey, appendRequestSeq);
    }
    const isCurrentRequest = () => (
      append
        ? replaceRequestSeqRef.current === replaceRequestSeq
          && appendRequestSeqByProjectRef.current.get(appendProjectKey) === appendRequestSeq
        : replaceRequestSeqRef.current === replaceRequestSeq
    );
    const requestedProjectIds = projectIdsKey === null
      ? null
      : projectIdsKey.split('\u0000').filter(Boolean);
    const targetProjectIds = requestedProjectIds === null
      ? null
      : fetchOptions?.projectId
        ? [fetchOptions.projectId]
        : requestedProjectIds;
    try {
      // Only show the full-page loading state on the very first fetch.
      // Subsequent refetches (triggered by SSE events) update data silently
      // to avoid unmounting SessionChat and disrupting the active conversation.
      if (append) {
        activeAppendProjectsRef.current.add(appendProjectKey);
        setLoadingMore(true);
        if (fetchOptions?.projectId) {
          setLoadingMoreProjectIds((current) => new Set(current).add(fetchOptions.projectId as string));
        }
      } else if (!initializedRef.current) {
        setLoading(true);
      }
      if (!append) {
        setRefreshing(true);
        activeAppendProjectsRef.current.clear();
        setLoadingMore(false);
        setLoadingMoreProjectIds(new Set());
      }
      setError(null);
      if (targetProjectIds?.length === 0) {
        setSessions([]);
        setHasMore(false);
        setHasMoreByProject({});
        setStatsByProject({});
        hasLoadedOnceRef.current = true;
        loadedQueryKeyRef.current = queryKey;
        return;
      }
      // Fetch only root sessions: child sessions are internal and never shown
      // in the sidebar, so excluding them avoids extra payload and filtering.
      const startMark = append ? 'sessions:list:older-start' : 'sessions:list:first-start';
      if (typeof performance !== 'undefined') performance.mark(startMark);
      const projectTargets = targetProjectIds ?? [undefined];
      const preserveLoadedDepth = !append && loadedQueryKeyRef.current === queryKey;
      const requests = projectTargets.map((projectId) => {
        const loadedCount = sessionsRef.current.filter((session) => (
          !optimisticSessionsRef.current.has(session.id)
          && (projectId === undefined || sessionEffectiveProjectId(session) === projectId)
        )).length;
        const requestLimit = append
          ? loadMorePageSize
          : preserveLoadedDepth
            ? Math.max(pageSize, loadedCount)
            : pageSize;
        const offset = append ? loadedCount : 0;
        return { projectId, requestLimit, offset };
      });
      // A first load may take another view's identical request from the last
      // moments (it shows what that view shows); a refresh only one started
      // after what it must show. Neither takes one from before a noted change.
      const joinAfter = fetchOptions?.firstLoad
        ? requestClock() - FIRST_LOAD_SHARE_MS
        : fetchOptions?.freshAfter ?? Number.POSITIVE_INFINITY;
      type ListResult = {
        projectId: string | undefined;
        requestLimit: number;
        response: Session[];
        stats?: SessionGroupStats;
      };
      const fetchIndividually = (batch: typeof requests) => Promise.all(batch.map(async ({ projectId, requestLimit, offset }): Promise<ListResult> => {
        const response = await sessionApi.list({
          view: 'list',
          manager: true,
          roots: true,
          limit: requestLimit,
          offset,
          search: search.trim() || undefined,
          projectID: projectId,
        });
        return { projectId, requestLimit, response };
      }));
      const fetchBatch = async (batch: typeof requests): Promise<ListResult[]> => {
        // "Load more" reads one project's next page; a page deeper than the
        // grouped limits keeps the old, unrestricted GET.
        if (targetProjectIds === null || append || batch.some(({ requestLimit }) => requestLimit > GROUPED_MAX_LIMIT)) {
          return fetchIndividually(batch);
        }
        try {
          const projects = batch.map(({ projectId, requestLimit, offset }) => ({
            projectID: projectId as string,
            limit: requestLimit,
            offset,
          }));
          const searchTerm = search.trim() || undefined;
          const groups = await shareRequest(
            SESSION_LIST_TOPIC,
            `list-grouped\u0000${shareScope}\u0000${JSON.stringify([projects, searchTerm ?? null])}`,
            joinAfter,
            () => sessionApi.listGrouped(projects, searchTerm),
          );
          if (!Array.isArray(groups) || groups.length !== batch.length || groups.some((group, index) => (
            group.projectID !== batch[index].projectId || !Array.isArray(group.items)
          ))) {
            throw new Error('Invalid grouped session list response');
          }
          return batch.map(({ projectId, requestLimit }, index) => {
            const { items, total, lastActivityAt } = groups[index];
            return {
              projectId,
              requestLimit,
              response: items,
              // Older servers send pages without statistics.
              stats: typeof total === 'number' ? { total, lastActivityAt: lastActivityAt ?? null } : undefined,
            };
          });
        } catch (groupedError: any) {
          if (!isCurrentRequest()) return [];
          // A frontend can temporarily be served by an older backend during upgrades.
          // Only a missing endpoint should trigger the more expensive legacy requests.
          if (groupedError?.response?.status !== 404 && groupedError?.response?.status !== 405) {
            throw groupedError;
          }
          return fetchIndividually(batch);
        }
      };
      // Bound each batch to the server's request limits. A single project
      // deeper than that limit keeps the old, unrestricted GET behavior.
      const batches: Array<typeof requests> = [];
      let batch: typeof requests = [];
      let batchLimit = 0;
      for (const request of requests) {
        if (batch.length && (batch.length >= GROUPED_MAX_PROJECTS || batchLimit + request.requestLimit > GROUPED_MAX_LIMIT)) {
          batches.push(batch);
          batch = [];
          batchLimit = 0;
        }
        if (request.requestLimit > GROUPED_MAX_LIMIT) {
          batches.push([request]);
        } else {
          batch.push(request);
          batchLimit += request.requestLimit;
        }
      }
      if (batch.length) batches.push(batch);
      const responses = (await Promise.all(batches.map(fetchBatch))).flat();
      if (!isCurrentRequest()) return;
      markMeasure(append ? 'sessions:list:older-page' : 'sessions:list:first-render', startMark);
      const nextSessions = responses.flatMap(({ response }) => (
        Array.isArray(response) ? response.filter(
          (s: any) => (!s.category || VISIBLE_CATEGORIES.has(s.category)) && !s.parentID,
        ) : []
      ));
      nextSessions.forEach((session: Session) => optimisticSessionsRef.current.delete(session.id));
      const nextHasMoreByProject = Object.fromEntries(
        responses
          .filter(({ projectId }) => projectId !== undefined)
          .map(({ projectId, requestLimit, response, stats }) => [
            projectId as string,
            Array.isArray(response) && (stats ? response.length < stats.total : response.length >= requestLimit),
          ]),
      );
      setHasMoreByProject((current) => append
        ? { ...current, ...nextHasMoreByProject }
        : nextHasMoreByProject);
      if (!append && targetProjectIds !== null) {
        const freshStats = new Map(responses.map(({ projectId, stats }) => [projectId, stats]));
        // A project read without statistics keeps the last known ones.
        setStatsByProject((current) => Object.fromEntries(targetProjectIds.flatMap((projectId) => {
          const stats = freshStats.get(projectId) ?? current[projectId];
          return stats ? [[projectId, stats]] : [];
        })));
      }
      setSessions((previous) => {
        if (append) return appendSessionList(previous, nextSessions);
        if (targetProjectIds === null) {
          return mergeSessionListWithOptimistic(nextSessions, optimisticSessionsRef.current);
        }
        const optimistic = new Map(
          Array.from(optimisticSessionsRef.current.entries()).filter(([, session]) => (
            targetProjectIds.includes(sessionEffectiveProjectId(session))
          )),
        );
        return mergeSessionListWithOptimistic(nextSessions, optimistic);
      });
      setHasMore(targetProjectIds === null
        ? responses.some(({ requestLimit, response }) => (
          Array.isArray(response) && response.length >= requestLimit
        ))
        : Object.values(nextHasMoreByProject).some(Boolean));
      hasLoadedOnceRef.current = true;
      loadedQueryKeyRef.current = queryKey;
    } catch (err: any) {
      if (!isCurrentRequest()) return;
      setError(err.message || 'Failed to fetch sessions');
      if (!append && !hasLoadedOnceRef.current) setSessions([]);
    } finally {
      if (append) {
        if (appendRequestSeqByProjectRef.current.get(appendProjectKey) === appendRequestSeq) {
          activeAppendProjectsRef.current.delete(appendProjectKey);
          setLoadingMore(activeAppendProjectsRef.current.size > 0);
          if (fetchOptions?.projectId) {
            setLoadingMoreProjectIds((current) => {
              const next = new Set(current);
              next.delete(fetchOptions.projectId as string);
              return next;
            });
          }
        }
      } else if (isCurrentRequest()) {
        setLoading(false);
        setRefreshing(false);
        initializedRef.current = true;
      }
    }
  }, [enabled, pageSize, loadMorePageSize, projectIdsKey, queryKey, search, shareScope]);

  const updateSessionTitle = useCallback((sessionId: string, title: string) => {
    noteSessionListChange();
    const optimistic = optimisticSessionsRef.current.get(sessionId);
    if (optimistic) {
      optimisticSessionsRef.current.set(sessionId, { ...optimistic, title });
    }
    setSessions(prev =>
      prev.map(session =>
        session.id === sessionId ? { ...session, title } : session,
      )
    );
  }, []);

  useEffect(() => {
    if (!enabled) {
      // Do not let an earlier request populate a disabled list.
      replaceRequestSeqRef.current += 1;
      return;
    }
    if (!hasLoadedOnceRef.current) {
      initializedRef.current = false;
    }
    void fetchSessions({ firstLoad: true });
  }, [enabled, fetchSessions]);

  const removeSession = useCallback((sessionId: string) => {
    noteSessionListChange();
    optimisticSessionsRef.current.delete(sessionId);
    setSessions(prev => prev.filter(s => s.id !== sessionId));
  }, []);

  const removeSessions = useCallback((sessionIds: string[]) => {
    noteSessionListChange();
    const idSet = new Set(sessionIds);
    sessionIds.forEach(sessionId => optimisticSessionsRef.current.delete(sessionId));
    setSessions(prev => prev.filter(s => !idSet.has(s.id)));
  }, []);

  const refetch = useCallback(
    (refetchOptions?: { freshAfter?: number }) => fetchSessions({ freshAfter: refetchOptions?.freshAfter }),
    [fetchSessions],
  );

  /** Optimistically prepend a newly created session without a full refetch. */
  const addSession = useCallback((session: Session) => {
    noteSessionListChange();
    optimisticSessionsRef.current.set(session.id, session);
    setSessions(prev => {
      if (prev.some(s => s.id === session.id)) return prev;
      return [session, ...prev];
    });
  }, []);

  return {
    sessions,
    loading,
    refreshing,
    error,
    refetch,
    updateSessionTitle,
    removeSession,
    removeSessions,
    addSession,
    hasMore,
    hasMoreByProject,
    statsByProject,
    loadingMore,
    loadingMoreProjectIds,
    loadMore: (projectId?: string) => fetchSessions({ append: true, projectId }),
  };
}

// Stopping the old run and restoring its file changes normally takes well
// under this; past it, showing what the server has beats showing nothing new.
const REWIND_TIMEOUT_MS = 15_000;

export function useSessionMessages(sessionId?: string) {
  const [messages, setMessages] = useState<Message[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [hasOlder, setHasOlder] = useState(false);
  const [hasNewer, setHasNewer] = useState(false);
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [loadingNewer, setLoadingNewer] = useState(false);
  const pageRef = useRef({ before: null as string | null, after: null as string | null, anchor: null as string | null });
  const pendingPageRef = useRef(new Map<string, symbol>());
  const messagesRef = useRef(messages);
  messagesRef.current = messages;
  const activeSessionIdRef = useRef(sessionId);
  const requestIdRef = useRef(0);
  const provisionalMessageIdsRef = useRef<Set<string>>(new Set());
  const messageMutationVersionsRef = useRef<Map<string, number>>(new Map());
  const deletedMessageVersionsRef = useRef(new Map<string, number>());
  const activeRequestVersionsRef = useRef(new Map<symbol, { generation: number; mutation: number }>());
  const mutationVersionRef = useRef(0);
  // Set from a resend / regenerate until the server has dropped the old
  // replies too: what it returns meanwhile would bring them back.
  const rewindTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  // The messages there were when it began. The new run's may arrive before
  // the request that asked for it returns.
  const beforeRewindIdsRef = useRef<Set<string> | null>(null);
  // The messages it cut. Work stopped for it still reports on them, which
  // would bring them back.
  const cutMessageIdsRef = useRef<Set<string>>(new Set());

  const endRewind = useCallback((): boolean => {
    if (rewindTimerRef.current === null) return false;
    clearTimeout(rewindTimerRef.current);
    rewindTimerRef.current = null;
    return true;
  }, []);

  const markMessageMutation = (messageId: string) => {
    mutationVersionRef.current += 1;
    messageMutationVersionsRef.current.set(messageId, mutationVersionRef.current);
  };

  const fetchMessages = useCallback(async (mode: 'refresh' | 'older' | 'newer' | 'focus' | 'latest' = 'refresh', target?: string) => {
    if (!sessionId || activeSessionIdRef.current !== sessionId) return;
    if (rewindTimerRef.current !== null && mode !== 'older') return;
    const extending = mode === 'older' || mode === 'newer';
    if (extending && pendingPageRef.current.has(mode)) return;
    const cursor = mode === 'older' ? pageRef.current.before : pageRef.current.after;
    if (extending && !cursor) return;
    const requestSessionId = sessionId;
    const requestId = extending ? requestIdRef.current : ++requestIdRef.current;
    const requestMutationVersion = mutationVersionRef.current;
    const requestToken = Symbol(mode);
    if (!extending) {
      pendingPageRef.current.clear();
      setLoadingOlder(false);
      setLoadingNewer(false);
    } else {
      pendingPageRef.current.set(mode, requestToken);
    }
    activeRequestVersionsRef.current.set(requestToken, { generation: requestId, mutation: requestMutationVersion });
    const anchor = mode === 'focus' ? target : mode === 'latest' ? null : pageRef.current.anchor;
    const isCurrentRequest = () => (
      activeSessionIdRef.current === requestSessionId
      && requestIdRef.current === requestId
    );
    
    try {
      if (mode === 'older') setLoadingOlder(true);
      else if (mode === 'newer') setLoadingNewer(true);
      else setLoading(true);
      setError(null);
      const startMark = 'session:messages:start';
      if (typeof performance !== 'undefined') performance.mark(startMark);
      const response = await client.get(`/api/session/${sessionId}/message`, {
        params: {
          page: true, limit: 50, include_archived: true,
          ...(mode === 'older' ? { before: cursor } : mode === 'newer' ? { after: cursor } : anchor ? { around: anchor } : {}),
        },
      });
      markMeasure('session:messages', startMark);
      if (!isCurrentRequest()) return;
      const messagesData = transformMessageResponse(response.data);
      const older = response.data?.hasMore === true;
      const newer = response.data?.hasNewer === true;
      const compare = (a: Message, b: Message) => a.timestamp - b.timestamp || a.id.localeCompare(b.id);
      const first = messagesData[0];
      const last = messagesData[messagesData.length - 1];
      const current = messagesRef.current;
      const currentIds = new Set(current
        .filter(message => !provisionalMessageIdsRef.current.has(message.id))
        .map(message => message.id));
      // A reconnect can miss more than one page. Without an overlap we cannot
      // claim that the retained window is continuous; use the new page's cursors.
      // A new SSE tail message is not proof that the intervening history loaded.
      const resetWindow = mode === 'refresh' && current.length > 0
        && !messagesData.some(message => currentIds.has(message.id));
      const keepOlderCursor = mode === 'refresh' && !resetWindow && first && current[0] && compare(current[0], first) < 0;
      const keepNewerCursor = mode === 'refresh' && !resetWindow && anchor && last && current.length > 0 && compare(current[current.length - 1], last) > 0;
      if (mode !== 'newer' && !keepOlderCursor) {
        pageRef.current.before = response.data?.nextBefore ?? null;
        setHasOlder(older);
      }
      if (mode !== 'older' && !keepNewerCursor) {
        pageRef.current.after = response.data?.nextAfter ?? null;
        setHasNewer(newer);
      }
      if (!extending) pageRef.current.anchor = anchor ?? null;
      const protectedMessageIds = new Set(
        Array.from(messageMutationVersionsRef.current.entries())
          .filter(([, version]) => version > requestMutationVersion)
          .map(([messageId]) => messageId),
      );
      messagesData.forEach((message) => {
        cutMessageIdsRef.current.delete(message.id); // the replay failed: it is still there
        if (!protectedMessageIds.has(message.id)) {
          provisionalMessageIdsRef.current.delete(message.id);
        }
      });
      const fetchedMessages = messagesData.filter(message => (
        (deletedMessageVersionsRef.current.get(message.id) ?? 0) <= requestMutationVersion
      ));
      setMessages(prev => {
        const replace = mode === 'focus' || mode === 'latest' || resetWindow;
        const complete = !older && !newer;
        const retained = replace || (!extending && complete) ? [] : prev.filter(message => (
          extending || (first && compare(message, first) < 0) || (anchor && last && compare(message, last) > 0)
        ));
        const byId = new Map(retained.map(message => [message.id, message]));
        for (const message of fetchedMessages) byId.set(message.id, message);
        return mergeCompleteFetchedMessages(
          prev, [...byId.values()].sort(compare), provisionalMessageIdsRef.current, protectedMessageIds,
        );
      });
      return true;
    } catch (err: any) {
      if (isCurrentRequest()) {
        setError(err.message || 'Failed to fetch messages');
      }
      return false;
    } finally {
      activeRequestVersionsRef.current.delete(requestToken);
      // A later response must not discard deletion/update protection needed by
      // another page that is still in flight. Retain only that request horizon.
      let oldestMutation = Infinity;
      activeRequestVersionsRef.current.forEach(request => {
        if (request.generation === requestIdRef.current) {
          oldestMutation = Math.min(oldestMutation, request.mutation);
        }
      });
      for (const versions of [messageMutationVersionsRef.current, deletedMessageVersionsRef.current]) {
        versions.forEach((version, messageId) => {
          if (version <= oldestMutation) versions.delete(messageId);
        });
      }
      if (isCurrentRequest()) {
        setLoading(false);
      }
      if (activeSessionIdRef.current === requestSessionId && extending && pendingPageRef.current.get(mode) === requestToken) {
        pendingPageRef.current.delete(mode);
        if (mode === 'older') setLoadingOlder(false);
        else setLoadingNewer(false);
      }
    }
  }, [sessionId]);

  // Reset state synchronously before paint when session changes
  // to prevent flash of welcome screen (useEffect runs AFTER paint)
  useLayoutEffect(() => {
    activeSessionIdRef.current = sessionId;
    endRewind();
    beforeRewindIdsRef.current = null;
    cutMessageIdsRef.current.clear();
    provisionalMessageIdsRef.current.clear();
    messageMutationVersionsRef.current.clear();
    deletedMessageVersionsRef.current.clear();
    activeRequestVersionsRef.current.clear();
    mutationVersionRef.current = 0;
    requestIdRef.current += 1;
    pageRef.current = { before: null, after: null, anchor: null };
    pendingPageRef.current.clear();
    setHasOlder(false);
    setHasNewer(false);
    setLoadingOlder(false);
    setLoadingNewer(false);
    setMessages([]);
    setError(null);
    if (sessionId) {
      setLoading(true);
    } else {
      setLoading(false);
    }
    return () => {
      endRewind();
    };
  }, [endRewind, sessionId]);

  useEffect(() => {
    fetchMessages();
  }, [fetchMessages]);

  /** Read the history again: the new run has started (``replayed``), or the replay failed. */
  const historyRewound = useCallback((replayed = false) => {
    if (!endRewind()) return;
    if (replayed || beforeRewindIdsRef.current === null) {
      // The request was accepted. What follows is the new run, and the message
      // a deep link opened the page around may be gone: go to the latest page.
      pageRef.current.anchor = null;
      pageRef.current.after = null;
      setHasNewer(false);
    } else {
      beforeRewindIdsRef.current = new Set(); // nothing to cut if the request still returns
    }
    void fetchMessages();
  }, [endRewind, fetchMessages]);

  /** Call before asking for a resend / regenerate; refetches wait for historyRewound(). */
  const beginHistoryRewind = useCallback(() => {
    endRewind();
    rewindTimerRef.current = setTimeout(() => historyRewound(), REWIND_TIMEOUT_MS);
    beforeRewindIdsRef.current = new Set(messagesRef.current.map((message) => message.id));
    requestIdRef.current += 1; // a response already on its way holds the old replies
    setLoading(false);
  }, [endRewind, historyRewound]);

  return {
    messages,
    loading,
    error,
    refetch: useCallback(() => fetchMessages(), [fetchMessages]),
    hasOlder,
    hasNewer,
    loadingOlder,
    loadingNewer,
    loadOlder: useCallback(() => fetchMessages('older'), [fetchMessages]),
    loadNewer: useCallback(() => fetchMessages('newer'), [fetchMessages]),
    loadLatest: useCallback(() => fetchMessages('latest'), [fetchMessages]),
    focusMessage: useCallback((messageId: string) => fetchMessages('focus', messageId), [fetchMessages]),
    addMessage: (message: Message) => {
      if (pageRef.current.after) void fetchMessages('latest');
      provisionalMessageIdsRef.current.add(message.id);
      markMessageMutation(message.id);
      setMessages(prev => [...prev, message]);
    },
    updateMessage: (messageInfo: any) => {
      if (cutMessageIdsRef.current.has(messageInfo.id)) return;
      if (pageRef.current.after && !messagesRef.current.some(message => message.id === messageInfo.id)) return;
      // A reply that was not there before is the new run's.
      if (messageInfo.role === 'assistant' && !messagesRef.current.some(message => message.id === messageInfo.id)) {
        historyRewound(true);
      }
      markMessageMutation(messageInfo.id);
      setMessages(prev => {
        const existingIndex = prev.findIndex(m => m.id === messageInfo.id);
        if (existingIndex >= 0) {
          const existing = prev[existingIndex];
          const updated = [...prev];
          updated[existingIndex] = {
            ...existing,
            ...messageInfo,
            parentID: messageInfo.parentID ?? existing.parentID,
            timestamp: messageInfo.time?.created || existing.timestamp,
            // Preserve compacted/finish from the authoritative refetch data —
            // SSE events never carry these fields, so a naive spread would
            // overwrite them with undefined.
            compacted: messageInfo.compacted ?? existing.compacted,
            finish: messageInfo.finish ?? existing.finish,
            tokens: messageInfo.tokens ?? existing.tokens,
            modelID: messageInfo.modelID ?? existing.modelID,
            providerID: messageInfo.providerID ?? existing.providerID,
            cost: messageInfo.cost ?? existing.cost,
          };
          return updated;
        }

        // If a user SSE message arrives and there's a temp placeholder, replace it
        // instead of appending (temp placeholder has parts=[] so no text duplication).
        if (messageInfo.role === 'user') {
          const tempIndex = prev.reduceRight(
            (found, m, i) =>
              found >= 0 ? found : m.role === 'user' && String(m.id).startsWith('temp-') ? i : -1,
            -1
          );
          if (tempIndex >= 0) {
            const updated = [...prev];
            provisionalMessageIdsRef.current.delete(updated[tempIndex].id);
            messageMutationVersionsRef.current.delete(updated[tempIndex].id);
            provisionalMessageIdsRef.current.add(messageInfo.id);
            const nextUser = {
              id: messageInfo.id,
              sessionID: messageInfo.sessionID,
              role: 'user' as const,
              parts: updated[tempIndex].parts,
              agent: messageInfo.agent,
              model: messageInfo.model,
              modelID: messageInfo.modelID,
              providerID: messageInfo.providerID,
              cost: messageInfo.cost,
              tokens: messageInfo.tokens,
              timestamp: messageInfo.time?.created || updated[tempIndex].timestamp,
            };
            updated[tempIndex] = nextUser;
            return normalizeMessageOrder(updated);
          }
        }

        // Add new message
        provisionalMessageIdsRef.current.add(messageInfo.id);
        const nextMessage = {
          id: messageInfo.id,
          sessionID: messageInfo.sessionID,
          role: messageInfo.role,
          parts: [],
          parentID: messageInfo.parentID,
          agent: messageInfo.agent,
          model: messageInfo.model,
          modelID: messageInfo.modelID,
          providerID: messageInfo.providerID,
          cost: messageInfo.cost,
          tokens: messageInfo.tokens,
          timestamp: messageInfo.time?.created || Date.now(),
        };

        return normalizeMessageOrder([...prev, {
          ...nextMessage,
        }]);
      });
    },
    /**
     * Incrementally update a message part for streaming rendering.
     * @param partInfo - Part object containing id, messageID, sessionID, type, text, etc.
     * @param delta - Optional text delta for this update.
     *
     * Every SSE update enters message state immediately so a following finish
     * event cannot overtake the final delta. Display-layer smoothing owns the
     * frame-level typing cadence and Markdown parse budget.
     */
    updateMessagePart: (partInfo: any, delta?: string) => {
      if (cutMessageIdsRef.current.has(partInfo.messageID)) return;
      if (pageRef.current.after && !messagesRef.current.some(message => message.id === partInfo.messageID)) return;
      markMessageMutation(partInfo.messageID);
      setMessages(prev => {
        if (!prev.some((message) => message.id === partInfo.messageID)) {
          provisionalMessageIdsRef.current.add(partInfo.messageID);
        }
        return applyMessagePartUpdate(prev, partInfo, delta);
      });
    },
    removeMessage: (messageId: string) => {
      provisionalMessageIdsRef.current.delete(messageId);
      messageMutationVersionsRef.current.delete(messageId);
      mutationVersionRef.current += 1;
      if (activeRequestVersionsRef.current.size > 0) {
        deletedMessageVersionsRef.current.set(messageId, mutationVersionRef.current);
      }
      setMessages(prev => prev.filter((message) => message.id !== messageId));
    },
    clearMessages: () => {
      endRewind();
      requestIdRef.current += 1;
      provisionalMessageIdsRef.current.clear();
      messageMutationVersionsRef.current.clear();
      deletedMessageVersionsRef.current.clear();
      activeRequestVersionsRef.current.clear();
      mutationVersionRef.current = 0;
      setMessages([]);
      setError(null);
      setLoading(false);
    },
    replaceMessageText: (messageId: string, partId: string, text: string) => {
      markMessageMutation(messageId);
      setMessages(prev => prev.map((message) => {
        if (message.id !== messageId) return message;

        const parts = [...(message.parts || [])];
        const targetPartIndex = parts.findIndex((part) => part.id === partId && part.type === 'text');
        if (targetPartIndex < 0) {
          return message;
        }
        parts[targetPartIndex] = {
          ...parts[targetPartIndex],
          text,
        };

        return {
          ...message,
          parts,
        };
      }));
    },
    markMessageStopped: (messageId: string) => {
      markMessageMutation(messageId);
      setMessages(prev => prev.map((message) => {
        if (message.id !== messageId) return message;
        if (message.finish === 'stop') return message;

        return {
          ...message,
          finish: 'stop',
          parts: finalizeStoppedMessageParts(message.parts),
        };
      }));
    },
    beginHistoryRewind,
    historyRewound,
    truncateAfterMessage: (messageId: string, options?: { includeTarget?: boolean }) => {
      const beforeRewind = beforeRewindIdsRef.current;
      beforeRewindIdsRef.current = null;
      setMessages(prev => {
        const targetIndex = prev.findIndex((message) => message.id === messageId);
        if (targetIndex < 0) return prev;
        const keepCount = options?.includeTarget ? targetIndex : targetIndex + 1;
        const arrivedSince = beforeRewind
          ? prev.slice(keepCount).filter((message) => !beforeRewind.has(message.id))
          : [];
        prev.slice(keepCount).forEach((message) => {
          if (arrivedSince.includes(message)) return;
          cutMessageIdsRef.current.add(message.id);
          provisionalMessageIdsRef.current.delete(message.id);
          messageMutationVersionsRef.current.delete(message.id);
        });
        return [...prev.slice(0, keepCount), ...arrivedSince];
      });
    },
  };
}
