import { act, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ReaStatus } from '@/api/rea';
import { PaneActiveContext } from '@/components/layout/PaneActiveContext';

const api = vi.hoisted(() => ({ status: vi.fn() }));

vi.mock('@/api/rea', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/rea')>();
  return { ...actual, reaApi: api };
});

import { __resetReaStateForTesting, useReaStatus } from './useRea';

function readyStatus(): ReaStatus {
  return {
    package: 'rea-agents',
    version: '6.4.0',
    state: 'ready',
    installed: true,
    tier: 'light',
    installedVersion: '6.4.0',
    canInstall: true,
    badge: false,
    firstInstallCompleted: true,
    installSessionId: null,
    removable: true,
    degradedProblems: [],
    verification: null,
    environment: { ok: true, nodeRequirement: '>=22', checks: [] },
    job: null,
    uninstallJob: null,
  };
}

function Probe() {
  useReaStatus({ watch: true });
  return null;
}

function inPane(active: boolean) {
  return <PaneActiveContext.Provider value={active}><Probe /></PaneActiveContext.Provider>;
}

async function settle() {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 20));
  });
}

beforeEach(() => {
  __resetReaStateForTesting();
  api.status.mockReset();
  api.status.mockResolvedValue(readyStatus());
});

afterEach(() => {
  __resetReaStateForTesting();
});

describe('REA status in a pane that goes off screen', () => {
  it('is read again as soon as its pane is shown again', async () => {
    const view = render(inPane(true));
    await vi.waitFor(() => expect(api.status).toHaveBeenCalledTimes(1));

    view.rerender(inPane(false));
    await settle();
    view.rerender(inPane(true));
    await settle();

    // Not 20 seconds later, at the next watch tick.
    expect(api.status).toHaveBeenCalledTimes(2);
  });

  it('is not read on window focus while its pane is hidden', async () => {
    render(inPane(false));
    await vi.waitFor(() => expect(api.status).toHaveBeenCalledTimes(1));

    act(() => {
      window.dispatchEvent(new Event('focus'));
    });
    await settle();

    expect(api.status).toHaveBeenCalledTimes(1);
  });

  it('is still read on window focus while its pane is on screen', async () => {
    render(inPane(true));
    await vi.waitFor(() => expect(api.status).toHaveBeenCalledTimes(1));

    act(() => {
      window.dispatchEvent(new Event('focus'));
    });

    await vi.waitFor(() => expect(api.status).toHaveBeenCalledTimes(2));
  });
});
