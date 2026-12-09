import { act, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { PaneActiveContext } from '@/components/layout/PaneActiveContext';

import { usePageVisible, useVisibleInterval } from './usePageVisible';

function setDocumentHidden(hidden: boolean) {
  act(() => {
    if (hidden) {
      Object.defineProperty(document, 'visibilityState', { value: 'hidden', configurable: true });
    } else {
      delete (document as unknown as Record<string, unknown>).visibilityState;
    }
    document.dispatchEvent(new Event('visibilitychange'));
  });
}

function Poller({ tick, intervalMs = 1_000, enabled }: { tick: () => void; intervalMs?: number | null; enabled?: boolean }) {
  useVisibleInterval(tick, intervalMs, { enabled });
  return null;
}

function inPane(active: boolean, child: JSX.Element) {
  return <PaneActiveContext.Provider value={active}>{child}</PaneActiveContext.Provider>;
}

describe('usePageVisible', () => {
  afterEach(() => setDocumentHidden(false));

  it('is true only while the pane is active and the tab is shown', () => {
    const seen: boolean[] = [];
    function Probe() {
      seen.push(usePageVisible());
      return null;
    }
    const view = render(inPane(true, <Probe />));
    expect(seen.at(-1)).toBe(true);

    setDocumentHidden(true);
    expect(seen.at(-1)).toBe(false);
    setDocumentHidden(false);
    expect(seen.at(-1)).toBe(true);

    view.rerender(inPane(false, <Probe />));
    expect(seen.at(-1)).toBe(false);
  });
});

describe('useVisibleInterval', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    setDocumentHidden(false);
    vi.useRealTimers();
  });

  it('ticks on the interval while visible', () => {
    const tick = vi.fn();
    render(<Poller tick={tick} />);
    act(() => {
      vi.advanceTimersByTime(3_000);
    });
    expect(tick).toHaveBeenCalledTimes(3);
  });

  it('stops while the tab is hidden and catches up once when it is shown again', () => {
    const tick = vi.fn();
    render(<Poller tick={tick} />);
    setDocumentHidden(true);
    act(() => {
      vi.advanceTimersByTime(10_000);
    });
    expect(tick).not.toHaveBeenCalled();

    setDocumentHidden(false);
    expect(tick).toHaveBeenCalledTimes(1);
    act(() => {
      vi.advanceTimersByTime(1_000);
    });
    expect(tick).toHaveBeenCalledTimes(2);
  });

  it('stops in an inactive pane and catches up when the pane comes back', () => {
    const tick = vi.fn();
    const view = render(inPane(false, <Poller tick={tick} />));
    act(() => {
      vi.advanceTimersByTime(10_000);
    });
    expect(tick).not.toHaveBeenCalled();

    view.rerender(inPane(true, <Poller tick={tick} />));
    expect(tick).toHaveBeenCalledTimes(1);
  });

  it('does not catch up after a pause it never missed a tick for', () => {
    const tick = vi.fn();
    const view = render(<Poller tick={tick} enabled={false} />);
    view.rerender(<Poller tick={tick} enabled />);
    expect(tick).not.toHaveBeenCalled();
    act(() => {
      vi.advanceTimersByTime(1_000);
    });
    expect(tick).toHaveBeenCalledTimes(1);
  });

  it('calls the latest callback without restarting the interval', () => {
    const first = vi.fn();
    const second = vi.fn();
    const view = render(<Poller tick={first} />);
    act(() => {
      vi.advanceTimersByTime(500);
    });
    view.rerender(<Poller tick={second} />);
    act(() => {
      vi.advanceTimersByTime(500);
    });
    expect(first).not.toHaveBeenCalled();
    expect(second).toHaveBeenCalledTimes(1);
  });

  it('stays off without an interval', () => {
    const tick = vi.fn();
    render(<Poller tick={tick} intervalMs={null} />);
    act(() => {
      vi.advanceTimersByTime(10_000);
    });
    expect(tick).not.toHaveBeenCalled();
  });
});
