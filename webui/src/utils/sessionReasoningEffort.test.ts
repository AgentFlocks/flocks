import { beforeEach, describe, expect, it } from 'vitest';

import type { ReasoningEffortOptions } from '@/types';
import {
  REASONING_EFFORT_DRAFT_STORAGE_KEY,
  REASONING_EFFORT_STORAGE_PREFIX,
  promoteDraftReasoningEffort,
  readSessionReasoningEffort,
  reasoningEffortLock,
  sendableReasoningEffort,
  writeSessionReasoningEffort,
} from './sessionReasoningEffort';

function options(changes: Partial<ReasoningEffortOptions> = {}): ReasoningEffortOptions {
  return {
    levels: ['low', 'medium', 'high', 'xhigh'],
    configured: null,
    default: 'high',
    effective: 'high',
    applies_when_off: false,
    pinned_by_extra_body: false,
    extra_body_effort: null,
    reasoning_off: false,
    ...changes,
  };
}

describe('sessionReasoningEffort storage', () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it('follows the model until a session chooses a level', () => {
    expect(readSessionReasoningEffort()).toBeNull();
    expect(readSessionReasoningEffort('session-1')).toBeNull();
    writeSessionReasoningEffort('session-1', 'xhigh');
    expect(readSessionReasoningEffort('session-1')).toBe('xhigh');
    expect(readSessionReasoningEffort('session-2')).toBeNull();
  });

  it('removes the entry when the session goes back to the model setting', () => {
    writeSessionReasoningEffort('session-1', 'low');
    writeSessionReasoningEffort('session-1', null);
    expect(localStorage.getItem(`${REASONING_EFFORT_STORAGE_PREFIX}session-1`)).toBeNull();
  });

  it('ignores a stored value that is no level', () => {
    localStorage.setItem(`${REASONING_EFFORT_STORAGE_PREFIX}session-1`, 'turbo');
    expect(readSessionReasoningEffort('session-1')).toBeNull();
  });

  it('hands the draft choice to the session its first message created', () => {
    writeSessionReasoningEffort(null, 'medium');
    promoteDraftReasoningEffort('session-new', 'medium');
    expect(readSessionReasoningEffort('session-new')).toBe('medium');
    expect(localStorage.getItem(REASONING_EFFORT_DRAFT_STORAGE_KEY)).toBeNull();
  });
});

describe('sendableReasoningEffort', () => {
  it('sends the choice when the model offers it', () => {
    expect(sendableReasoningEffort('low', options())).toBe('low');
  });

  it('sends nothing to follow the model, for an unknown model, or for a level the model lacks', () => {
    expect(sendableReasoningEffort(null, options())).toBeNull();
    expect(sendableReasoningEffort('low', null)).toBeNull();
    expect(sendableReasoningEffort('max', options())).toBeNull();
  });

  it('sends nothing while extra_body fixes the level or reasoning is off', () => {
    expect(reasoningEffortLock(options({ pinned_by_extra_body: true, extra_body_effort: 'max' }))).toBe('pinned');
    expect(sendableReasoningEffort('low', options({ pinned_by_extra_body: true }))).toBeNull();
    expect(reasoningEffortLock(options({ reasoning_off: true }))).toBe('off');
    expect(sendableReasoningEffort('low', options({ reasoning_off: true }))).toBeNull();
  });

  it('still sends the level to a model that uses it with reasoning off', () => {
    const kimi = options({ levels: ['low', 'high', 'max'], reasoning_off: true, applies_when_off: true });
    expect(reasoningEffortLock(kimi)).toBeNull();
    expect(sendableReasoningEffort('max', kimi)).toBe('max');
  });
});
