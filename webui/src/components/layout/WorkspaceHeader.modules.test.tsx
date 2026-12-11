import { act, render } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Blocks } from 'lucide-react';

import WorkspaceHeader from './WorkspaceHeader';

vi.mock('@/components/pluginAccess/AccessTodoCards', () => ({ default: () => <div /> }));
vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, options?: { count?: number }) => (options?.count !== undefined ? `${key}:${options.count}` : key),
    i18n: { language: 'zh-CN', changeLanguage: vi.fn() },
  }),
}));

// jsdom lays nothing out: the widths the header reads come from here.
const layout = { room: 600, tabs: 400, actions: 100 };
let resized: (() => void) | null = null;
let observed: Element[] = [];

function box() {
  return document.querySelector('[data-workspace-header] .group\\/modules') as HTMLElement;
}

function renderHeader(modulesHidden = false) {
  return render(
    <MemoryRouter>
      <WorkspaceHeader
        productName="Flocks"
        workspaces={[]}
        currentWorkspace={null}
        onSelectWorkspace={vi.fn()}
        hasUnseenSuites={false}
        modulesHidden={modulesHidden}
        moduleActions={<button type="button"><Blocks /><span data-testid="words">添加场景</span></button>}
        notifications={[]}
        onOpenNotification={vi.fn()}
        onOpenShortcuts={vi.fn()}
        onOpenMobileNav={vi.fn()}
      />
    </MemoryRouter>,
  );
}

function resize(next: Partial<typeof layout>) {
  Object.assign(layout, next);
  act(() => resized?.());
}

describe('WorkspaceHeader: the words after the module tabs', () => {
  beforeEach(() => {
    Object.assign(layout, { room: 600, tabs: 400, actions: 100 });
    resized = null;
    observed = [];
    vi.stubGlobal('ResizeObserver', class {
      constructor(callback: () => void) { resized = callback; }
      observe(element: Element) { observed.push(element); }
      disconnect() {}
    });
    // The row of tabs, the room they share with the actions, and the actions:
    // while crowded the words are hidden, so the actions read narrower (the plus alone).
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function rect(this: HTMLElement) {
      let width = 0;
      if (this.hasAttribute('data-module-tabs')) width = layout.tabs;
      else if (this.classList.contains('group/modules')) width = layout.room;
      else if (this.parentElement?.classList.contains('group/modules') && this.tagName !== 'NAV') {
        width = box().hasAttribute('data-crowded') ? 32 : layout.actions;
      }
      return { width, height: 0, top: 0, left: 0, right: width, bottom: 0, x: 0, y: 0, toJSON: () => ({}) } as DOMRect;
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it('keeps the words while tabs and actions fit side by side', () => {
    renderHeader();
    expect(box()).not.toHaveAttribute('data-crowded');
  });

  it('drops the words when the tabs need the room, and does not flip back while the plus alone would fit', () => {
    renderHeader();
    resize({ room: 480 });
    expect(box()).toHaveAttribute('data-crowded', 'true');
    // 400 of tabs and 32 of plus fit in 480, but the words would not (400 + 100): stay crowded.
    resize({});
    expect(box()).toHaveAttribute('data-crowded', 'true');
    resize({ room: 500 });
    expect(box()).not.toHaveAttribute('data-crowded');
  });

  it('watches the row of tabs itself, which keeps resizing after the nav stops growing', () => {
    renderHeader();
    // The nav stops at the room it has; only the row inside it tells that a tab was pinned at the exact fit.
    expect(observed).toContain(document.querySelector('[data-module-tabs]'));
  });

  it('crowds when more tabs are pinned in the same room', () => {
    renderHeader();
    resize({ tabs: 560 });
    expect(box()).toHaveAttribute('data-crowded', 'true');
    resize({ tabs: 400 });
    expect(box()).not.toHaveAttribute('data-crowded');
  });

  it('measures nothing when the tabs are hidden', () => {
    layout.room = 10;
    renderHeader(true);
    expect(box()).not.toHaveAttribute('data-crowded');
    expect(resized).toBeNull();
  });
});
