import type { ReasoningEffortOptions } from '@/types';

/** The reasoning-effort levels a chat turn can ask for, lowest first (the backend's semantic levels). */
export const REASONING_EFFORT_LEVELS = ['minimal', 'low', 'medium', 'high', 'xhigh', 'max'] as const;
export type ReasoningEffortLevel = (typeof REASONING_EFFORT_LEVELS)[number];
/** A session's choice in the composer; null follows the model's own setting. */
export type ReasoningEffortChoice = ReasoningEffortLevel | null;

export const REASONING_EFFORT_STORAGE_PREFIX = 'flocks:session-reasoning-effort:';
export const REASONING_EFFORT_DRAFT_STORAGE_KEY = `${REASONING_EFFORT_STORAGE_PREFIX}draft`;

export function isReasoningEffortLevel(value: unknown): value is ReasoningEffortLevel {
  return typeof value === 'string' && (REASONING_EFFORT_LEVELS as readonly string[]).includes(value);
}

function storageKey(sessionId?: string | null): string {
  return sessionId
    ? `${REASONING_EFFORT_STORAGE_PREFIX}${sessionId}`
    : REASONING_EFFORT_DRAFT_STORAGE_KEY;
}

export function readSessionReasoningEffort(sessionId?: string | null): ReasoningEffortChoice {
  if (typeof window === 'undefined') return null;
  try {
    const stored = window.localStorage.getItem(storageKey(sessionId));
    return isReasoningEffortLevel(stored) ? stored : null;
  } catch {
    return null;
  }
}

export function writeSessionReasoningEffort(
  sessionId: string | null | undefined,
  choice: ReasoningEffortChoice,
): void {
  if (typeof window === 'undefined') return;
  try {
    const key = storageKey(sessionId);
    if (choice === null) {
      window.localStorage.removeItem(key);
    } else {
      window.localStorage.setItem(key, choice);
    }
  } catch {
    // Composer preferences must never block the chat flow.
  }
}

/** The new chat's first message created its session: the draft's choice now belongs to it. */
export function promoteDraftReasoningEffort(sessionId: string, choice: ReasoningEffortChoice): void {
  writeSessionReasoningEffort(sessionId, choice);
  writeSessionReasoningEffort(null, null);
}

/** Why the model's requests ignore a choice made here, if they do. */
export function reasoningEffortLock(
  options: ReasoningEffortOptions | null | undefined,
): 'pinned' | 'off' | null {
  if (!options) return null;
  if (options.pinned_by_extra_body) return 'pinned';
  if (options.reasoning_off && !options.applies_when_off) return 'off';
  return null;
}

/**
 * The level to send with a prompt: the session's choice when the model offers
 * it and its requests would use it. Otherwise nothing is sent, and the model's
 * own setting applies (a choice the model lacks is kept for the models that
 * have it).
 */
export function sendableReasoningEffort(
  choice: ReasoningEffortChoice,
  options: ReasoningEffortOptions | null | undefined,
): ReasoningEffortLevel | null {
  if (!choice || !options || reasoningEffortLock(options)) return null;
  return options.levels.includes(choice) ? choice : null;
}
