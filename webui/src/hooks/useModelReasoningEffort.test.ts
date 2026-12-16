import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { ReasoningEffortOptions } from '@/types';
import { useModelReasoningEffort } from './useModelReasoningEffort';

const { modelSettingsAPI } = vi.hoisted(() => ({
  modelSettingsAPI: { get: vi.fn() },
}));

vi.mock('@/api/provider', () => ({ modelSettingsAPI }));

type SettingsResponse = { data: { reasoning_effort_options: ReasoningEffortOptions | null } };
type Model = { providerID: string; modelID: string } | null;

const levels: ReasoningEffortOptions = {
  levels: ['low', 'medium', 'high', 'xhigh'],
  configured: null,
  default: 'high',
  effective: 'high',
  applies_when_off: false,
  pinned_by_extra_body: false,
  extra_body_effort: null,
  reasoning_off: false,
};
const gpt = { providerID: 'openai', modelID: 'gpt-5' };
const minimax = { providerID: 'minimax', modelID: 'MiniMax-M3' };

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

function renderEffort(model: Model) {
  return renderHook(({ current }: { current: Model }) => useModelReasoningEffort(current), {
    initialProps: { current: model },
  });
}

describe('useModelReasoningEffort', () => {
  beforeEach(() => {
    modelSettingsAPI.get.mockReset();
  });

  it('tells a read in flight, a model with levels, one without and a failed read apart', async () => {
    const read = deferred<SettingsResponse>();
    modelSettingsAPI.get.mockReturnValueOnce(read.promise);
    const { result, rerender } = renderEffort(gpt);
    expect(result.current.status).toBe('loading');
    expect(result.current.options).toBeNull();

    await act(async () => { read.resolve({ data: { reasoning_effort_options: levels } }); await read.promise; });
    expect(result.current.status).toBe('ready');
    expect(result.current.options).toEqual(levels);

    modelSettingsAPI.get.mockResolvedValueOnce({ data: { reasoning_effort_options: null } });
    rerender({ current: minimax });
    expect(result.current.status).toBe('loading');
    await waitFor(() => expect(result.current.status).toBe('unsupported'));
    expect(result.current.options).toBeNull();

    modelSettingsAPI.get.mockRejectedValueOnce(new Error('offline'));
    rerender({ current: { providerID: 'openai', modelID: 'o3' } });
    await waitFor(() => expect(result.current.status).toBe('failed'));
    expect(result.current.options).toBeNull();

    rerender({ current: null });
    expect(result.current.status).toBe('idle');
  });

  it('settles a send once the levels still loading arrive, sharing the page\'s read', async () => {
    const read = deferred<SettingsResponse>();
    modelSettingsAPI.get.mockReturnValueOnce(read.promise);
    const { result } = renderEffort(gpt);
    let settled: unknown = 'waiting';
    const settling = result.current.settle().then((value) => { settled = value; });
    await act(async () => { await Promise.resolve(); });
    expect(settled).toBe('waiting');

    await act(async () => { read.resolve({ data: { reasoning_effort_options: levels } }); await settling; });
    expect(settled).toEqual(expect.objectContaining({ status: 'ready', options: levels }));
    expect(modelSettingsAPI.get).toHaveBeenCalledTimes(1);
  });

  it('settles a send just after a model switch with the new model\'s levels', async () => {
    modelSettingsAPI.get.mockResolvedValueOnce({ data: { reasoning_effort_options: levels } });
    const { result, rerender } = renderEffort(gpt);
    await waitFor(() => expect(result.current.status).toBe('ready'));

    const read = deferred<SettingsResponse>();
    modelSettingsAPI.get.mockReturnValueOnce(read.promise);
    rerender({ current: minimax });
    const settling = result.current.settle();
    await act(async () => { read.resolve({ data: { reasoning_effort_options: null } }); await read.promise; });
    await expect(settling).resolves.toEqual(expect.objectContaining({ status: 'unsupported', options: null }));
    expect(modelSettingsAPI.get).toHaveBeenLastCalledWith('minimax', 'MiniMax-M3', { reasoning: true });
  });

  it('does not hold a send up while it reads a model it has read again', async () => {
    modelSettingsAPI.get.mockResolvedValueOnce({ data: { reasoning_effort_options: levels } });
    const { result } = renderEffort(gpt);
    await waitFor(() => expect(result.current.status).toBe('ready'));

    modelSettingsAPI.get.mockReturnValueOnce(new Promise(() => {}));
    act(() => result.current.refresh());
    expect(modelSettingsAPI.get).toHaveBeenCalledTimes(2);
    expect(result.current.status).toBe('ready');
    await expect(result.current.settle()).resolves.toEqual(expect.objectContaining({ status: 'ready', options: levels }));
  });

  it('settles a failed read at once, and waits for a retry in flight', async () => {
    modelSettingsAPI.get.mockRejectedValueOnce(new Error('offline'));
    const { result } = renderEffort(gpt);
    await waitFor(() => expect(result.current.status).toBe('failed'));
    await expect(result.current.settle()).resolves.toEqual(expect.objectContaining({ status: 'failed', options: null }));
    expect(modelSettingsAPI.get).toHaveBeenCalledTimes(1);

    const retry = deferred<SettingsResponse>();
    modelSettingsAPI.get.mockReturnValueOnce(retry.promise);
    act(() => result.current.refresh());
    const settling = result.current.settle();
    await act(async () => { retry.resolve({ data: { reasoning_effort_options: levels } }); await retry.promise; });
    await expect(settling).resolves.toEqual(expect.objectContaining({ status: 'ready', options: levels }));
    expect(result.current.status).toBe('ready');
  });

  it('settles to nothing without a model', async () => {
    const { result } = renderEffort(null);
    expect(result.current.status).toBe('idle');
    await expect(result.current.settle()).resolves.toBeNull();
    expect(modelSettingsAPI.get).not.toHaveBeenCalled();
  });
});
