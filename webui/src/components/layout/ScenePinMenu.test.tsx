import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import type { HubSceneSuite } from '@/api/hub';
import ScenePinMenu from './ScenePinMenu';

const { setScenePinned, toastError } = vi.hoisted(() => ({ setScenePinned: vi.fn(), toastError: vi.fn() }));

vi.mock('@/pages/SceneSuites/pins', () => ({ setScenePinned }));
vi.mock('@/components/common/Toast', () => ({ useToast: () => ({ error: toastError, success: vi.fn(), warning: vi.fn(), info: vi.fn() }) }));
vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, options?: { count?: number }) => (options?.count === undefined ? key : `${key}:${options.count}`),
    i18n: { language: 'zh-CN' },
  }),
}));

const ready = { installed: true, state: 'installed', enabled: true, configured: true, hasWebui: true } as const;

function suite(id: string, over: Partial<HubSceneSuite> = {}): HubSceneSuite {
  return {
    id, name: id, nameCn: `${id}-名称`, description: '', version: '1.0.0', edition: 'oss', origin: 'builtin',
    workspaceId: `${id}_ui`, ...ready, ...over,
  } as HubSceneSuite;
}

function renderMenu(suites: HubSceneSuite[]) {
  return render(<MemoryRouter><ScenePinMenu suites={suites} /></MemoryRouter>);
}

function open() {
  fireEvent.click(screen.getByRole('button', { name: 'pinScenes' }));
  return screen.getByRole('menu', { name: 'pinScenes' });
}

describe('ScenePinMenu', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setScenePinned.mockResolvedValue(undefined);
  });

  it('says what it is for in words whether or not a scene is pinned; the words give way when the tabs are crowded', () => {
    const view = renderMenu([suite('a')]);
    expect(screen.getByRole('button', { name: 'pinScenes' })).toHaveTextContent('pinScenes');
    view.rerender(<MemoryRouter><ScenePinMenu suites={[suite('a', { pinOrder: 0 })]} /></MemoryRouter>);
    const trigger = screen.getByRole('button', { name: 'pinScenes' });
    expect(trigger).toHaveTextContent('pinScenes');
    expect(trigger).toHaveAttribute('title', 'pinScenesHint');
    expect(within(trigger).getByText('pinScenes')).toHaveClass('max-md:hidden', 'group-data-[crowded]/modules:hidden');
  });

  it('is not there when no scene can be pinned', () => {
    renderMenu([suite('plain', { hasWebui: false, workspaceId: null }), suite('absent', { installed: false, state: 'available' })]);
    expect(screen.queryByRole('button', { name: 'pinScenes' })).not.toBeInTheDocument();
  });

  it('pins and unpins in place, pinned scenes first, and keeps the menu open', async () => {
    renderMenu([suite('b'), suite('a', { pinOrder: 0 })]);
    const menu = open();
    const items = within(menu).getAllByRole('menuitemcheckbox');
    expect(items.map((item) => item.textContent)).toEqual(['a-名称', 'b-名称']);
    expect(items[0]).toHaveAttribute('aria-checked', 'true');
    expect(within(menu).getByText('pinScenesCount:1')).toBeInTheDocument();
    fireEvent.click(items[1]);
    await waitFor(() => expect(setScenePinned).toHaveBeenCalledWith('b', true));
    fireEvent.click(items[0]);
    await waitFor(() => expect(setScenePinned).toHaveBeenCalledWith('a', false));
    expect(screen.getByRole('menu', { name: 'pinScenes' })).toBeInTheDocument();
  });

  it('has no limit, and says why a scene cannot be pinned yet: still to configure, switched off', () => {
    renderMenu([
      suite('one', { pinOrder: 0 }), suite('two', { pinOrder: 1 }), suite('three', { pinOrder: 2 }),
      suite('more'), suite('todo', { configured: false }), suite('off', { enabled: false }),
    ]);
    const menu = open();
    const item = (name: string) => within(menu).getByRole('menuitemcheckbox', { name: new RegExp(`^${name}-名称`) });
    // Three pinned: a fourth can join them.
    expect(within(menu).getByText('pinScenesCount:3')).toBeInTheDocument();
    expect(item('more')).toBeEnabled();
    expect(item('todo')).toBeDisabled();
    expect(item('todo')).toHaveTextContent('pinSceneNeedsConfig');
    expect(item('off')).toHaveTextContent('pinSceneOff');
    // A pinned one can always come off.
    expect(item('one')).toBeEnabled();
  });

  it('moves the keyboard past scenes that cannot be pinned', () => {
    renderMenu([suite('a'), suite('todo', { configured: false }), suite('b')]);
    const trigger = screen.getByRole('button', { name: 'pinScenes' });
    trigger.focus();
    fireEvent.keyDown(trigger, { key: 'ArrowDown' });
    const menu = screen.getByRole('menu', { name: 'pinScenes' });
    expect(within(menu).getByRole('menuitemcheckbox', { name: /^a-名称/ })).toHaveFocus();
    fireEvent.keyDown(menu, { key: 'ArrowDown' });
    expect(within(menu).getByRole('menuitemcheckbox', { name: /^b-名称/ })).toHaveFocus();
    fireEvent.keyDown(menu, { key: 'ArrowDown' });
    expect(within(menu).getByRole('menuitem', { name: 'manageScenes' })).toHaveFocus();
  });

  it('opens on the first scene that can be pinned when the first one cannot', () => {
    renderMenu([suite('todo', { configured: false }), suite('a')]);
    const trigger = screen.getByRole('button', { name: 'pinScenes' });
    trigger.focus();
    fireEvent.keyDown(trigger, { key: 'ArrowDown' });
    expect(within(screen.getByRole('menu', { name: 'pinScenes' })).getByRole('menuitemcheckbox', { name: /^a-名称/ })).toHaveFocus();
  });

  it('says the tabs are reordered by dragging them', () => {
    renderMenu([suite('a')]);
    expect(within(open()).getByText('pinScenesOrderHint')).toBeInTheDocument();
  });

  it('says so when a pin is not saved', async () => {
    setScenePinned.mockRejectedValue(new Error('boom'));
    renderMenu([suite('a')]);
    fireEvent.click(within(open()).getByRole('menuitemcheckbox', { name: /^a-名称/ }));
    await waitFor(() => expect(toastError).toHaveBeenCalledWith('pinSceneFailed', expect.any(String)));
  });

  it('leads to scene management', () => {
    renderMenu([suite('a')]);
    expect(within(open()).getByRole('menuitem', { name: 'manageScenes' })).toHaveAttribute('href', '/scenes/suites');
  });
});
