import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { useState } from 'react';
import OperationDock, {
  AUTO_CLOSE_MS,
  completeOperation,
  createOperation,
  failOperation,
  type OperationProgress,
} from './OperationDock';

vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key: string) => key, i18n: { language: 'zh-CN' } }),
}));

/** The page's own keeping of the operations: hiding one sets its ``visible`` off. */
function Page({ initial, onHide }: { initial: OperationProgress[]; onHide: (key: string) => void }) {
  const [operations, setOperations] = useState(initial);
  (window as unknown as { setOperations: typeof setOperations }).setOperations = setOperations;
  return (
    <OperationDock
      operations={operations}
      onHide={(key) => {
        onHide(key);
        setOperations((current) => current.map((item) => (item.key === key ? { ...item, visible: false } : item)));
      }}
      onRetry={() => undefined}
    />
  );
}

const set = (change: (current: OperationProgress[]) => OperationProgress[]) => act(() => {
  (window as unknown as { setOperations: (change: (current: OperationProgress[]) => OperationProgress[]) => void }).setOperations(change);
});
const pass = (ms: number) => act(() => { vi.advanceTimersByTime(ms); });
const operation = (suiteId: string, kind: Parameters<typeof createOperation>[0] = 'install') => createOperation(kind, suiteId, `${suiteId}-名称`, '1.0.0');
const dock = () => screen.queryByTestId('scene-operation-dock');

describe('OperationDock: a finished operation closes by itself', () => {
  beforeEach(() => { vi.useFakeTimers(); });
  afterEach(() => { vi.useRealTimers(); });

  it('closes the card of a successful operation three seconds on, not sooner', () => {
    const onHide = vi.fn();
    const installed = completeOperation(operation('demo'));
    render(<Page initial={[installed]} onHide={onHide} />);
    expect(AUTO_CLOSE_MS).toBe(3000);
    expect(within(dock() as HTMLElement).getByText('progress.installSuccess')).toBeInTheDocument();
    pass(2999);
    expect(onHide).not.toHaveBeenCalled();
    pass(1);
    expect(onHide).toHaveBeenCalledTimes(1);
    expect(onHide).toHaveBeenCalledWith(installed.key);
    expect(dock()).toBeNull();
  });

  it.each(['update', 'uninstall', 'uninstallDelete', 'delete'] as const)('does the same for a finished %s', (kind) => {
    const onHide = vi.fn();
    render(<Page initial={[completeOperation(operation('demo', kind))]} onHide={onHide} />);
    pass(AUTO_CLOSE_MS);
    expect(onHide).toHaveBeenCalledTimes(1);
  });

  it('counts from when the operation finishes, and leaves one still running alone', () => {
    const onHide = vi.fn();
    const running = operation('demo');
    render(<Page initial={[running]} onHide={onHide} />);
    pass(10_000);
    expect(onHide).not.toHaveBeenCalled();
    set((current) => current.map((item) => completeOperation(item)));
    pass(2999);
    expect(onHide).not.toHaveBeenCalled();
    pass(1);
    expect(onHide).toHaveBeenCalledWith(running.key);
  });

  it('is not put off by the progress of another operation meanwhile', () => {
    // The page draws the window again at every progress event of any operation: the three seconds of
    // a finished one do not start over for that.
    const onHide = vi.fn();
    const installed = completeOperation(operation('done'));
    const running = operation('busy');
    render(<Page initial={[installed, running]} onHide={onHide} />);
    pass(2000);
    set((current) => current.map((item) => (item.key === running.key ? { ...item, items: [{ type: 'skill', id: 'part', status: 'installing' }] } : item)));
    pass(1000);
    expect(onHide.mock.calls).toEqual([[installed.key]]);
    expect(within(dock() as HTMLElement).getByText('busy-名称')).toBeInTheDocument();
  });

  it('keeps a failed or an interrupted operation until it is closed by hand', () => {
    const onHide = vi.fn();
    const failed = failOperation(operation('broken'), '组件安装失败');
    const cancelled = failOperation(operation('stopped'), '连接中断', true);
    render(<Page initial={[failed, cancelled]} onHide={onHide} />);
    pass(60_000);
    expect(onHide).not.toHaveBeenCalled();
    expect(within(dock() as HTMLElement).getByText('组件安装失败')).toBeInTheDocument();
    // Next to them, a finished one still goes by itself: each card on its own.
    const installed = completeOperation(operation('fine'));
    set((current) => [...current, installed]);
    pass(AUTO_CLOSE_MS);
    expect(onHide.mock.calls).toEqual([[installed.key]]);
    expect(within(dock() as HTMLElement).getByText('组件安装失败')).toBeInTheDocument();
  });

  it('closed by hand first, nothing more happens when the three seconds are up', () => {
    const onHide = vi.fn();
    render(<Page initial={[completeOperation(operation('demo'))]} onHide={onHide} />);
    pass(1000);
    fireEvent.click(within(dock() as HTMLElement).getByText('progress.close'));
    expect(onHide).toHaveBeenCalledTimes(1);
    pass(10_000);
    expect(onHide).toHaveBeenCalledTimes(1);
  });

  it('closes just the same with the pointer on it', () => {
    // The window comes up over the bottom-right cards, often under the pointer that pressed 安装 there:
    // a pointer resting on it must not keep it open.
    const onHide = vi.fn();
    render(<Page initial={[completeOperation(operation('demo'))]} onHide={onHide} />);
    fireEvent.mouseEnter(dock() as HTMLElement);
    fireEvent.mouseOver(dock() as HTMLElement);
    fireEvent.focus(within(dock() as HTMLElement).getByText('progress.close'));
    pass(AUTO_CLOSE_MS);
    expect(onHide).toHaveBeenCalledTimes(1);
  });

  it('a finished card shown again counts its three seconds anew', () => {
    const onHide = vi.fn();
    const installed = completeOperation(operation('demo'));
    render(<Page initial={[installed]} onHide={onHide} />);
    pass(AUTO_CLOSE_MS);
    expect(dock()).toBeNull();
    set((current) => current.map((item) => ({ ...item, visible: true })));
    expect(dock()).not.toBeNull();
    pass(AUTO_CLOSE_MS - 1);
    expect(onHide).toHaveBeenCalledTimes(1);
    pass(1);
    expect(onHide).toHaveBeenCalledTimes(2);
  });
});

describe('OperationDock: colours of a running and of a refused operation', () => {
  const BUSY = '该场景正在安装、更新或卸载，请等这次操作结束后再试。';
  const bar = () => within(dock() as HTMLElement).getByRole('progressbar').firstElementChild as HTMLElement;

  it('shows an operation under way in blue, not in the red of a failure', () => {
    render(<Page initial={[operation('demo', 'update')]} onHide={() => undefined} />);
    expect(bar()).toHaveClass('bg-sky-500');
    expect(bar()).not.toHaveClass('bg-red-500');
  });

  it('tells a scene busy with another operation as a notice: nothing failed, it may be retried', () => {
    const busy = failOperation(operation('demo', 'update'), BUSY, false, true);
    expect(busy.status).toBe('failed');
    expect(busy.busy).toBe(true);
    expect(busy.steps.some((step) => step.status === 'failed')).toBe(false);
    render(<Page initial={[busy]} onHide={() => undefined} />);
    const card = dock() as HTMLElement;
    expect(within(card).getByText('progress.busy').closest('span')).toHaveClass('text-amber-700');
    expect(within(card).queryByText('progress.failed')).toBeNull();
    expect(within(card).getByText(BUSY)).toHaveClass('bg-amber-50');
    expect(bar()).toHaveClass('bg-gray-300');
    expect(card.querySelector('.text-red-700, .bg-red-50, .bg-red-500, .text-red-600')).toBeNull();
    expect(within(card).getByText('progress.retry')).toBeInTheDocument();
  });

  it('keeps a real failure red', () => {
    render(<Page initial={[failOperation(operation('demo', 'update'), '组件安装失败')]} onHide={() => undefined} />);
    const card = dock() as HTMLElement;
    expect(within(card).getByText('progress.failed', { selector: 'span.rounded' })).toHaveClass('text-red-700');
    expect(within(card).getByText('组件安装失败')).toHaveClass('bg-red-50');
    expect(bar()).toHaveClass('bg-red-500');
  });
});
